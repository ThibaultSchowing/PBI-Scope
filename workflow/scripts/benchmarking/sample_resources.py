#!/usr/bin/env python3
"""Sample whole-run resource usage while the pipeline runs.

Snakemake's per-rule ``benchmark:`` directive records each job's own peak
memory, which is **not** what a reviewer asking "how much RAM does this need"
wants: with ``--cores N`` several jobs run at once, and the machine's
requirement is the peak of the *sum*, not the largest single job. This sampler
walks the process tree at a fixed interval and records the aggregate, so the
concurrent peak is measurable.

Run it as a sidecar (``scripts/run_pipeline_benchmark.sh`` does this):

    python3 workflow/scripts/benchmarking/sample_resources.py \\
        --output pipeline_logs/benchmarks/run_resource_samples.tsv \\
        --interval 5 --pid $SNAKEMAKE_PID

It terminates when the watched process exits, or on SIGINT/SIGTERM, flushing
after every sample so a killed run still yields usable data.

Linux-only: it reads ``/proc`` directly rather than depending on psutil, so it
can also be run on the Docker host outside the pipeline's conda environment.
With ``--cgroup`` it additionally records the container's cgroup v2 memory
counters, which include page cache and are what the kernel's OOM killer looks
at.
"""

from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Iterator, Optional

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
CLOCK_TICKS = os.sysconf("SC_CLK_TCK")

COLUMNS = [
    "timestamp",
    "elapsed_s",
    # host-side process tree (the client, when the work runs in a container)
    "n_processes",
    "rss_bytes",
    "rss_gib",
    "cpu_seconds_total",
    "cpu_percent",
    "load1",
    # this process's own cgroup (set when the sampler itself runs in a container)
    "cgroup_memory_current_bytes",
    "cgroup_memory_peak_bytes",
    # the watched container's cgroup, measured from the host (--container)
    "container_memory_anon_bytes",
    "container_memory_working_set_bytes",
    "container_memory_current_bytes",
    "container_memory_peak_bytes",
    "container_cpu_percent",
    "container_cpu_seconds_total",
]


def _read(path: str) -> Optional[str]:
    try:
        with open(path) as fh:
            return fh.read()
    except (OSError, ValueError):
        return None


def _iter_pids() -> Iterator[int]:
    for name in os.listdir("/proc"):
        if name.isdigit():
            yield int(name)


def _descendants(root_pid: int) -> set[int]:
    """Every PID in the tree rooted at ``root_pid``, including itself.

    Built from a single /proc pass: a job that forks between reads is simply
    picked up by the next sample.
    """
    parent_of: dict[int, int] = {}
    for pid in _iter_pids():
        stat = _read(f"/proc/{pid}/stat")
        if not stat:
            continue
        # comm may contain spaces and parentheses; fields follow the last ')'
        try:
            rest = stat[stat.rindex(")") + 2:].split()
            parent_of[pid] = int(rest[1])
        except (ValueError, IndexError):
            continue

    children: dict[int, list[int]] = {}
    for pid, ppid in parent_of.items():
        children.setdefault(ppid, []).append(pid)

    tree = {root_pid}
    stack = [root_pid]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in tree:
                tree.add(child)
                stack.append(child)
    return tree


def _process_usage(pids: set[int]) -> tuple[int, int, float]:
    """Return (process count, summed RSS bytes, summed CPU seconds)."""
    n = 0
    rss = 0
    cpu_ticks = 0
    for pid in pids:
        statm = _read(f"/proc/{pid}/statm")
        stat = _read(f"/proc/{pid}/stat")
        if not statm or not stat:
            continue  # exited between listing and reading
        try:
            rss += int(statm.split()[1]) * PAGE_SIZE
            fields = stat[stat.rindex(")") + 2:].split()
            # utime, stime, cutime, cstime are fields 12-15 after comm
            cpu_ticks += sum(int(fields[i]) for i in (11, 12))
        except (ValueError, IndexError):
            continue
        n += 1
    return n, rss, cpu_ticks / CLOCK_TICKS


def _cgroup_memory(root: str = "/sys/fs/cgroup") -> tuple[Optional[int], Optional[int]]:
    """cgroup v2 ``memory.current`` and ``memory.peak`` under ``root``."""
    out: list[Optional[int]] = []
    for name in ("memory.current", "memory.peak"):
        raw = _read(f"{root}/{name}")
        try:
            out.append(int(raw.strip()) if raw else None)
        except ValueError:
            out.append(None)
    return out[0], out[1]


class ContainerWatcher:
    """Measure a Docker container's cgroup from the host.

    The pipeline runs inside a container, so its processes are children of the
    container runtime — *not* of the ``docker compose run`` client this script
    is given as ``--pid``. Walking that client's process tree therefore measures
    the CLI (tens of MB) and misses the entire pipeline. This class reads the
    container's own cgroup v2 files instead.

    Three memory figures are recorded, because they answer different questions
    and conflating them is how a benchmark ends up overstating its needs:

    ``anon``
        anonymous pages — the true working set, closest to "how much RAM does
        this need".
    ``working_set``
        ``memory.current`` minus inactive file cache, which is what
        ``docker stats`` shows.
    ``current`` / ``peak``
        everything the cgroup is charged for, page cache included. On a
        pipeline that writes hundreds of GB this is dominated by cache and can
        approach the machine's RAM while the real requirement is far smaller.
        It is still the figure the kernel's OOM killer acts on.
    """

    CGROUP_ROOTS = ("/sys/fs/cgroup/system.slice/docker-{id}.scope",
                    "/sys/fs/cgroup/docker/{id}",
                    "/sys/fs/cgroup/memory/docker/{id}")

    def __init__(self, name_filter: str) -> None:
        self.name_filter = name_filter
        self.full_id: Optional[str] = None
        self.cgroup: Optional[str] = None
        self._prev: Optional[tuple[float, float]] = None  # (time, cpu seconds)

    # -- discovery ---------------------------------------------------------
    def _docker(self, *args: str) -> Optional[str]:
        try:
            res = subprocess.run(("docker",) + args, capture_output=True,
                                 text=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            return None
        return res.stdout.strip() if res.returncode == 0 else None

    def resolve(self) -> bool:
        """Find the container and its cgroup. True when both are in hand."""
        if self.cgroup and Path(self.cgroup).is_dir():
            return True
        ids = self._docker("ps", "--filter", f"name={self.name_filter}",
                           "--format", "{{.ID}}")
        if not ids:
            self.full_id = self.cgroup = None
            return False
        full = self._docker("inspect", "-f", "{{.Id}}", ids.splitlines()[0])
        if not full:
            return False
        self.full_id = full
        for template in self.CGROUP_ROOTS:
            candidate = template.format(id=full)
            if Path(candidate).is_dir():
                self.cgroup = candidate
                return True
        self.cgroup = None
        return False

    @property
    def running(self) -> bool:
        return bool(self.cgroup and Path(self.cgroup).is_dir())

    # -- measurement -------------------------------------------------------
    def _memory_stat(self) -> dict[str, int]:
        raw = _read(f"{self.cgroup}/memory.stat") or ""
        out: dict[str, int] = {}
        for line in raw.splitlines():
            parts = line.split()
            if len(parts) == 2:
                try:
                    out[parts[0]] = int(parts[1])
                except ValueError:
                    continue
        return out

    def _cpu_seconds(self) -> Optional[float]:
        raw = _read(f"{self.cgroup}/cpu.stat") or ""
        for line in raw.splitlines():
            if line.startswith("usage_usec"):
                try:
                    return int(line.split()[1]) / 1_000_000
                except (ValueError, IndexError):
                    return None
        return None

    def sample(self, now: float) -> dict:
        """One measurement, or empty strings when the container is not up."""
        blank = {"container_memory_anon_bytes": "",
                 "container_memory_working_set_bytes": "",
                 "container_memory_current_bytes": "",
                 "container_memory_peak_bytes": "",
                 "container_cpu_percent": "",
                 "container_cpu_seconds_total": ""}
        if not self.resolve():
            return blank

        current, peak = _cgroup_memory(self.cgroup)
        stat = self._memory_stat()
        anon = stat.get("anon")
        inactive_file = stat.get("inactive_file")
        working_set = None
        if current is not None and inactive_file is not None:
            working_set = max(current - inactive_file, 0)

        cpu_total = self._cpu_seconds()
        cpu_percent = ""
        if cpu_total is not None and self._prev is not None:
            dt = now - self._prev[0]
            if dt > 0:
                cpu_percent = f"{(cpu_total - self._prev[1]) / dt * 100:.1f}"
        if cpu_total is not None:
            self._prev = (now, cpu_total)

        return {
            "container_memory_anon_bytes": "" if anon is None else anon,
            "container_memory_working_set_bytes": ("" if working_set is None
                                                   else working_set),
            "container_memory_current_bytes": "" if current is None else current,
            "container_memory_peak_bytes": "" if peak is None else peak,
            "container_cpu_percent": cpu_percent,
            "container_cpu_seconds_total": ("" if cpu_total is None
                                            else f"{cpu_total:.1f}"),
        }


def _load1() -> Optional[float]:
    raw = _read("/proc/loadavg")
    try:
        return float(raw.split()[0]) if raw else None
    except (ValueError, IndexError):
        return None


def _alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()


def sample_once(root_pid: int, started: float, prev_cpu: Optional[tuple[float, float]],
                with_cgroup: bool,
                container: Optional["ContainerWatcher"] = None,
                ) -> tuple[dict, tuple[float, float]]:
    """Take one sample. Returns the row and the (time, cpu_seconds) carry-over."""
    now = time.time()
    n, rss, cpu_total = _process_usage(_descendants(root_pid))
    cpu_percent = ""
    if prev_cpu is not None:
        dt = now - prev_cpu[0]
        if dt > 0:
            cpu_percent = f"{(cpu_total - prev_cpu[1]) / dt * 100:.1f}"
    mem_current, mem_peak = _cgroup_memory() if with_cgroup else (None, None)
    row = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)),
        "elapsed_s": f"{now - started:.1f}",
        "n_processes": n,
        "rss_bytes": rss,
        "rss_gib": f"{rss / 1024 ** 3:.3f}",
        "cpu_seconds_total": f"{cpu_total:.1f}",
        "cpu_percent": cpu_percent,
        "load1": "" if _load1() is None else f"{_load1():.2f}",
        "cgroup_memory_current_bytes": "" if mem_current is None else mem_current,
        "cgroup_memory_peak_bytes": "" if mem_peak is None else mem_peak,
    }
    row.update(container.sample(now) if container is not None
               else {c: "" for c in COLUMNS if c.startswith("container_")})
    return row, (now, cpu_total)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True, help="TSV file to write")
    parser.add_argument("--interval", type=float, default=5.0,
                        help="seconds between samples (default 5)")
    parser.add_argument("--pid", type=int, default=None,
                        help="root PID of the tree to watch; sampling stops when it "
                             "exits (default: this process's parent)")
    parser.add_argument("--max-duration", type=float, default=None,
                        help="stop after this many seconds (default: no limit)")
    parser.add_argument("--no-cgroup", action="store_true",
                        help="skip cgroup v2 memory counters")
    parser.add_argument("--container", default=None, metavar="NAME_FILTER",
                        help="also measure a Docker container's cgroup from the "
                             "host, matched by name (e.g. "
                             "'pbi-scope-pipeline-run'). Required when the work "
                             "runs in a container: the --pid process tree then "
                             "holds only the docker client.")
    parser.add_argument("--stop-when-container-exits", action="store_true",
                        help="with --container, stop once the container is gone "
                             "even if the watched PID lingers")
    args = parser.parse_args(argv)

    root_pid = args.pid if args.pid is not None else os.getppid()
    if not _alive(root_pid):
        print(f"ERROR: PID {root_pid} is not running", file=sys.stderr)
        return 2

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)

    stop = {"flag": False}

    def _handler(signum, _frame):
        stop["flag"] = True

    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, _handler)

    watcher = ContainerWatcher(args.container) if args.container else None
    if watcher is not None:
        # Give the container a moment to appear; the driver starts both at once.
        for _ in range(60):
            if watcher.resolve():
                print(f"Watching container {watcher.full_id[:12]} "
                      f"({watcher.cgroup})")
                break
            time.sleep(1.0)
        else:
            print(f"WARNING: no container matching '{args.container}' found; "
                  f"recording host-side figures only", file=sys.stderr)

    started = time.time()
    prev_cpu: Optional[tuple[float, float]] = None
    n_samples = 0
    container_seen = watcher.running if watcher is not None else False
    with open(out, "w", buffering=1) as fh:
        fh.write("\t".join(COLUMNS) + "\n")
        while not stop["flag"] and _alive(root_pid):
            if args.max_duration is not None and time.time() - started >= args.max_duration:
                break
            row, prev_cpu = sample_once(root_pid, started, prev_cpu,
                                        not args.no_cgroup, watcher)
            fh.write("\t".join(str(row[c]) for c in COLUMNS) + "\n")
            n_samples += 1
            if watcher is not None:
                if watcher.running:
                    container_seen = True
                elif container_seen and args.stop_when_container_exits:
                    print("Container exited; stopping")
                    break
            # Sleep in slices so a signal is honoured promptly.
            deadline = time.time() + args.interval
            while time.time() < deadline and not stop["flag"] and _alive(root_pid):
                time.sleep(min(0.25, max(0.0, deadline - time.time())))

    print(f"Wrote {n_samples} samples over {time.time() - started:.0f}s to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

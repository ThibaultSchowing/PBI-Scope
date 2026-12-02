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
import sys
import time
from pathlib import Path
from typing import Iterator, Optional

PAGE_SIZE = os.sysconf("SC_PAGE_SIZE")
CLOCK_TICKS = os.sysconf("SC_CLK_TCK")

COLUMNS = [
    "timestamp",
    "elapsed_s",
    "n_processes",
    "rss_bytes",
    "rss_gib",
    "cpu_seconds_total",
    "cpu_percent",
    "load1",
    "cgroup_memory_current_bytes",
    "cgroup_memory_peak_bytes",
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


def _cgroup_memory() -> tuple[Optional[int], Optional[int]]:
    """cgroup v2 ``memory.current`` and ``memory.peak`` for this container."""
    out = []
    for name in ("memory.current", "memory.peak"):
        raw = _read(f"/sys/fs/cgroup/{name}")
        try:
            out.append(int(raw.strip()) if raw else None)
        except ValueError:
            out.append(None)
    return out[0], out[1]


def _load1() -> Optional[float]:
    raw = _read("/proc/loadavg")
    try:
        return float(raw.split()[0]) if raw else None
    except (ValueError, IndexError):
        return None


def _alive(pid: int) -> bool:
    return Path(f"/proc/{pid}").exists()


def sample_once(root_pid: int, started: float, prev_cpu: Optional[tuple[float, float]],
                with_cgroup: bool) -> tuple[dict, tuple[float, float]]:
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

    started = time.time()
    prev_cpu: Optional[tuple[float, float]] = None
    n_samples = 0
    with open(out, "w", buffering=1) as fh:
        fh.write("\t".join(COLUMNS) + "\n")
        while not stop["flag"] and _alive(root_pid):
            if args.max_duration is not None and time.time() - started >= args.max_duration:
                break
            row, prev_cpu = sample_once(root_pid, started, prev_cpu, not args.no_cgroup)
            fh.write("\t".join(str(row[c]) for c in COLUMNS) + "\n")
            n_samples += 1
            # Sleep in slices so a signal is honoured promptly.
            deadline = time.time() + args.interval
            while time.time() < deadline and not stop["flag"] and _alive(root_pid):
                time.sleep(min(0.25, max(0.0, deadline - time.time())))

    print(f"Wrote {n_samples} samples over {time.time() - started:.0f}s to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

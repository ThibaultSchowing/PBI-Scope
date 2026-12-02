#!/usr/bin/env python3
"""Describe the machine a benchmark ran on.

Resource figures are meaningless without the hardware they were measured on,
and reviewers ask for it explicitly. This writes a JSON record of the CPU
model and core count, total RAM, storage type backing the data directory,
kernel, container runtime and the versions of the tools that matter.

    python3 workflow/scripts/benchmarking/describe_environment.py \\
        --output pipeline_logs/benchmarks/host_description.json \\
        --data-path /data

Run it on the Docker **host** as well as inside the container when the two
differ: the ``--label`` flag records which one a file describes. Nothing here
is specific to PBI-Scope, and no user-identifying information (hostname, user
name, paths outside those given) is collected, so the output can be published
alongside the manuscript.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional


def _read(path: str) -> Optional[str]:
    try:
        return Path(path).read_text()
    except OSError:
        return None


def _cpu_info() -> dict:
    info: dict = {
        "logical_cores": os.cpu_count(),
        "model": None,
        "physical_cores": None,
        "sockets": None,
        "max_mhz": None,
    }
    cpuinfo = _read("/proc/cpuinfo") or ""
    models = re.findall(r"^model name\s*:\s*(.+)$", cpuinfo, re.M)
    if models:
        info["model"] = models[0].strip()
    cores = re.findall(r"^cpu cores\s*:\s*(\d+)$", cpuinfo, re.M)
    physical_ids = set(re.findall(r"^physical id\s*:\s*(\d+)$", cpuinfo, re.M))
    if cores:
        info["physical_cores"] = int(cores[0]) * max(len(physical_ids), 1)
    if physical_ids:
        info["sockets"] = len(physical_ids)
    mhz = _read("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
    if mhz:
        try:
            info["max_mhz"] = round(int(mhz.strip()) / 1000, 1)
        except ValueError:
            pass
    # cgroup CPU quota: what the container may actually use.
    quota = _read("/sys/fs/cgroup/cpu.max")
    if quota:
        parts = quota.split()
        if len(parts) == 2 and parts[0] != "max":
            try:
                info["cgroup_cpu_limit"] = round(int(parts[0]) / int(parts[1]), 2)
            except (ValueError, ZeroDivisionError):
                pass
        else:
            info["cgroup_cpu_limit"] = None
    return info


def _memory_info() -> dict:
    out: dict = {"total_bytes": None, "total_gib": None, "cgroup_limit_bytes": None}
    meminfo = _read("/proc/meminfo") or ""
    m = re.search(r"^MemTotal:\s*(\d+) kB$", meminfo, re.M)
    if m:
        total = int(m.group(1)) * 1024
        out["total_bytes"] = total
        out["total_gib"] = round(total / 1024 ** 3, 1)
    limit = _read("/sys/fs/cgroup/memory.max")
    if limit and limit.strip() != "max":
        try:
            out["cgroup_limit_bytes"] = int(limit.strip())
            out["cgroup_limit_gib"] = round(out["cgroup_limit_bytes"] / 1024 ** 3, 1)
        except ValueError:
            pass
    return out


def _exists(path: Path) -> Optional[bool]:
    """``path.exists()`` that reports rather than raises.

    On Python 3.13 ``Path.exists`` propagates ``PermissionError`` when a parent
    directory is not traversable — which is exactly the case for a Docker
    volume mountpoint inspected as a non-root user. Returns None when the
    answer cannot be determined.
    """
    try:
        return path.exists()
    except OSError:
        return None


def _storage_info(path: Path) -> dict:
    """Filesystem and rotational flag for the device backing ``path``.

    Never raises: an unreadable path yields a record saying so, because a
    missing hardware detail must not abort a measured run.
    """
    out: dict = {"path": str(path), "exists": _exists(path)}
    if out["exists"] is None:
        out["error"] = "not readable by this user"
        return out
    try:
        usage = shutil.disk_usage(path)
        out.update(total_bytes=usage.total, used_bytes=usage.used,
                   free_bytes=usage.free,
                   total_gib=round(usage.total / 1024 ** 3, 1),
                   free_gib=round(usage.free / 1024 ** 3, 1))
    except OSError:
        pass
    try:
        st = os.stat(path)
        major, minor = os.major(st.st_dev), os.minor(st.st_dev)
        out["device"] = f"{major}:{minor}"
        # Resolve to the parent block device to read the rotational flag.
        dev_link = Path(f"/sys/dev/block/{major}:{minor}")
        if dev_link.exists():
            resolved = dev_link.resolve()
            for candidate in (resolved, resolved.parent):
                rot = candidate / "queue" / "rotational"
                if rot.exists():
                    flag = rot.read_text().strip()
                    out["rotational"] = flag == "1"
                    out["storage_type"] = "HDD" if flag == "1" else "SSD/NVMe"
                    break
    except OSError:
        pass
    # Filesystem type from /proc/mounts: longest matching mount point.
    mounts = _read("/proc/mounts") or ""
    best = ("", "")
    for line in mounts.splitlines():
        fields = line.split()
        if len(fields) >= 3 and str(path).startswith(fields[1]) and len(fields[1]) > len(best[0]):
            best = (fields[1], fields[2])
    if best[0]:
        out["mount_point"], out["filesystem"] = best
    return out


def _command_version(args: list[str]) -> Optional[str]:
    if not shutil.which(args[0]):
        return None
    try:
        res = subprocess.run(args, capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.SubprocessError):
        return None
    text = (res.stdout or res.stderr or "").strip()
    return text.splitlines()[0] if text else None


def _software_info() -> dict:
    info = {
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "kernel": platform.release(),
        "snakemake": _command_version(["snakemake", "--version"]),
        "docker": _command_version(["docker", "--version"]),
        "blastn": _command_version(["blastn", "-version"]),
        "in_container": Path("/.dockerenv").exists(),
    }
    for module in ("duckdb", "pandas", "numpy", "pyfaidx"):
        try:
            info[module] = __import__(module).__version__
        except Exception:
            info[module] = None
    info["pbi"] = os.environ.get("PBI_VERSION") or None
    info["pbi_git_commit"] = os.environ.get("PBI_GIT_COMMIT") or None
    return info


def describe(data_path: Path, label: str) -> dict:
    record: dict = {"label": label}
    # Each section is independent: one unreadable path or missing tool must not
    # cost us the rest of the description.
    for key, fn in (("cpu", _cpu_info), ("memory", _memory_info),
                    ("software", _software_info)):
        try:
            record[key] = fn()
        except Exception as exc:  # noqa: BLE001 - diagnostics, never fatal
            record[key] = {"error": f"{type(exc).__name__}: {exc}"}
    try:
        record["storage"] = _storage_info(data_path)
    except Exception as exc:  # noqa: BLE001
        record["storage"] = {"path": str(data_path),
                             "error": f"{type(exc).__name__}: {exc}"}
    return record


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--data-path", default=os.environ.get("DATA_PATH", "/data"),
                        help="path whose backing storage is described")
    parser.add_argument("--label", default="container",
                        help="what this record describes, e.g. 'container' or 'docker-host'")
    args = parser.parse_args(argv)

    record = describe(Path(args.data_path), args.label)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2) + "\n")

    cpu, mem = record["cpu"], record["memory"]
    print(f"{args.label}: {cpu.get('model')} ({cpu.get('logical_cores')} logical "
          f"cores), {mem.get('total_gib')} GiB RAM, "
          f"{record['storage'].get('storage_type', 'unknown storage')} → {out}")
    if "error" in record["storage"]:
        print(f"  note: storage for {record['storage']['path']}: "
              f"{record['storage']['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

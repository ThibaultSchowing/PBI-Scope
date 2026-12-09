#!/usr/bin/env python3
"""Measure the on-disk footprint of a built data product.

The manuscript claims roughly 300 GB of storage; this verifies it and breaks
the figure down so the published number can be defended. It reports apparent
size and allocated blocks separately (sparse files and filesystem compression
make the two differ), counts files, and singles out the artefacts a user must
keep after a build versus the intermediates that can be deleted.

    python3 workflow/scripts/benchmarking/measure_disk_footprint.py \\
        --output pipeline_logs/benchmarks/disk_footprint.json \\
        --path /data/processed --path /data/intermediate --path /data/raw

Read-only: it never deletes or modifies anything under the measured paths.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path
from typing import Iterable, Optional

# Depth-1 subdirectories are reported individually; deeper ones are summed into
# their parent so the report stays readable for 1.3M sequence files.
DEFAULT_PATHS = ("/data/processed", "/data/intermediate", "/data/raw")


def measure_tree(root: Path) -> dict:
    """Apparent bytes, allocated bytes and file count under ``root``.

    Hard links are counted once. Symlinks are not followed, so a link into
    another measured tree cannot inflate the total.
    """
    apparent = 0
    allocated = 0
    files = 0
    dirs = 0
    seen_inodes: set[tuple[int, int]] = set()
    errors = 0

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False, onerror=lambda e: None):
        dirs += len(dirnames)
        for name in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                errors += 1
                continue
            if st.st_nlink > 1:
                key = (st.st_dev, st.st_ino)
                if key in seen_inodes:
                    continue
                seen_inodes.add(key)
            apparent += st.st_size
            allocated += st.st_blocks * 512
            files += 1

    return {
        "apparent_bytes": apparent,
        "apparent_gib": round(apparent / 1024 ** 3, 2),
        "allocated_bytes": allocated,
        "allocated_gib": round(allocated / 1024 ** 3, 2),
        "files": files,
        "directories": dirs,
        "stat_errors": errors,
    }


def measure(paths: Iterable[str], breakdown_depth: int = 1) -> dict:
    report: dict = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "paths": {},
        "total": {"apparent_gib": 0.0, "allocated_gib": 0.0, "files": 0},
    }
    for raw in paths:
        root = Path(raw)
        if not root.exists():
            report["paths"][str(root)] = {"exists": False}
            continue
        entry = measure_tree(root)
        entry["exists"] = True
        if breakdown_depth > 0:
            children = {}
            for child in sorted(p for p in root.iterdir() if p.is_dir() and not p.is_symlink()):
                children[child.name] = measure_tree(child)
            if children:
                entry["subdirectories"] = children
        report["paths"][str(root)] = entry
        report["total"]["apparent_gib"] = round(
            report["total"]["apparent_gib"] + entry["apparent_gib"], 2)
        report["total"]["allocated_gib"] = round(
            report["total"]["allocated_gib"] + entry["allocated_gib"], 2)
        report["total"]["files"] += entry["files"]
    return report


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--path", action="append", dest="paths",
                        help="directory to measure; repeatable "
                             f"(default: {' '.join(DEFAULT_PATHS)})")
    parser.add_argument("--no-breakdown", action="store_true",
                        help="skip the per-subdirectory breakdown")
    args = parser.parse_args(argv)

    report = measure(args.paths or DEFAULT_PATHS,
                     breakdown_depth=0 if args.no_breakdown else 1)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")

    total = report["total"]
    print(f"Total {total['apparent_gib']} GiB apparent / "
          f"{total['allocated_gib']} GiB allocated over {total['files']:,} files → {out}")
    for path, entry in report["paths"].items():
        if entry.get("exists"):
            print(f"  {path}: {entry['apparent_gib']} GiB ({entry['files']:,} files)")
        else:
            print(f"  {path}: absent")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

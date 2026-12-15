#!/usr/bin/env python3
"""Keep a copy of ``pipeline_logs/`` before a run can overwrite it.

Snakemake removes a rule's outputs before re-running that rule, and several
files under ``pipeline_logs/`` are rule outputs: ``host_metadata.csv``,
``assembly_metadata.csv``, ``phage_host_links.csv``, the host status report, the
validation reports. A rebuild therefore destroys the evidence of the previous
run before producing the new one, and some of those files need a full 17-hour
pipeline run to regenerate. Part of one run's evidence has already been lost
that way.

``protected()`` is the wrong instrument: it makes Snakemake refuse to re-run the
rule at all, which blocks the rebuild instead of preserving its predecessor.
What is needed is a copy taken *before* the first job starts, which is what
Snakemake's ``onstart`` handler is for — it runs after the DAG is built and
before any job executes, and does not run at all under ``--dry-run``.

The copy lands in a timestamped directory under a retention root, and older
retention directories are pruned to the last ``keep``.

Note on what this does and does not protect against: the default retention root
lives on the same filesystem as the logs themselves, so this guards against
Snakemake deleting a file, not against losing the disk. Point
``PBI_LOGS_RETENTION_DIR`` at another mount for that.

Can also be run by hand::

    python workflow/scripts/retention/retain_logs.py pipeline_logs --keep 5
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

#: Default number of past runs kept.
DEFAULT_KEEP = 5

#: Name of the retention directory created inside the logs directory when no
#: other root is configured. It is skipped when copying, so retained runs are
#: never copied into one another.
DEFAULT_SUBDIR = "retained"

#: Written into each retention directory so a copy can be identified later.
MANIFEST_NAME = "RETENTION.json"

#: Directories never worth retaining: regenerated on every run and large.
SKIP_NAMES = {"__pycache__", ".ipynb_checkpoints"}


def run_id(now: Optional[datetime] = None) -> str:
    """Timestamp used to name a retention directory, as the benchmark runs do."""
    now = now or datetime.now(timezone.utc)
    return now.strftime("%Y%m%dT%H%M%SZ")


def _tree_size(path: Path) -> tuple[int, int]:
    """(file count, total bytes) under ``path``."""
    files = 0
    size = 0
    for entry in path.rglob("*"):
        if entry.is_file() and not entry.is_symlink():
            files += 1
            try:
                size += entry.stat().st_size
            except OSError:
                pass
    return files, size


def prune(retention_root: Path, keep: int, log: Callable[[str], None] = print) -> list[Path]:
    """Delete all but the ``keep`` most recent retention directories.

    Only directories that carry a manifest are considered, so nothing a user put
    in the retention root by hand is ever removed.
    """
    if keep < 1:
        raise ValueError(f"keep must be at least 1, got {keep}")
    if not retention_root.is_dir():
        return []
    candidates = sorted(
        (p for p in retention_root.iterdir() if p.is_dir() and (p / MANIFEST_NAME).is_file()),
        key=lambda p: p.name,
    )
    removed = []
    for stale in candidates[:-keep] if len(candidates) > keep else []:
        log(f"   🧹 Pruning old retained run: {stale.name}")
        shutil.rmtree(stale, ignore_errors=True)
        removed.append(stale)
    return removed


def retain_logs(
    logs_dir: os.PathLike | str,
    retention_root: os.PathLike | str | None = None,
    keep: int = DEFAULT_KEEP,
    now: Optional[datetime] = None,
    log: Callable[[str], None] = print,
) -> Optional[Path]:
    """Copy ``logs_dir`` into a timestamped directory and prune old ones.

    Returns the directory written, or ``None`` when there was nothing to retain.
    Never raises on an ordinary failure: losing the previous run's evidence is
    bad, but failing the run that is about to produce new evidence is worse, so
    problems are reported and the run continues.
    """
    logs = Path(logs_dir)
    if not logs.is_dir():
        log(f"   ℹ️  No logs directory to retain at {logs}")
        return None

    root = Path(retention_root) if retention_root else logs / DEFAULT_SUBDIR
    try:
        root = root.resolve()
        logs_resolved = logs.resolve()
    except OSError as error:  # pragma: no cover - unreadable path
        log(f"   ⚠️  Could not resolve retention paths: {error}")
        return None

    if root == logs_resolved:
        log(f"   ⚠️  Retention root is the logs directory itself ({root}); skipping")
        return None

    # The retention root is usually inside the logs directory, so it must not be
    # copied into itself. Anything else nested inside it is skipped for the same
    # reason.
    inside = root == logs_resolved or logs_resolved in root.parents

    destination = root / run_id(now)
    if destination.exists():
        log(f"   ℹ️  {destination} already exists; skipping")
        return None

    def ignore(directory: str, names: list[str]) -> set[str]:
        skipped = {name for name in names if name in SKIP_NAMES}
        if inside:
            here = Path(directory).resolve()
            for name in names:
                candidate = here / name
                if candidate == root or candidate in root.parents:
                    skipped.add(name)
        return skipped

    try:
        root.mkdir(parents=True, exist_ok=True)
        shutil.copytree(logs, destination, ignore=ignore, symlinks=True)
        files, size = _tree_size(destination)
        (destination / MANIFEST_NAME).write_text(
            json.dumps(
                {
                    "retained_at": (now or datetime.now(timezone.utc)).isoformat(),
                    "source": str(logs_resolved),
                    "files": files,
                    "bytes": size,
                },
                indent=2,
            )
            + "\n",
            encoding="utf-8",
        )
        log(
            f"   📦 Retained {files:,} files ({size / 1e9:.2f} GB) to {destination}"
        )
    except Exception as error:
        log(f"   ⚠️  Could not retain {logs}: {error}")
        shutil.rmtree(destination, ignore_errors=True)
        return None

    try:
        prune(root, keep, log=log)
    except Exception as error:  # pragma: no cover - defensive
        log(f"   ⚠️  Could not prune {root}: {error}")

    return destination


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("logs_dir", help="the pipeline_logs directory to retain")
    parser.add_argument(
        "--retention-root",
        default=os.getenv("PBI_LOGS_RETENTION_DIR") or None,
        help=f"where to write the copy (default: <logs_dir>/{DEFAULT_SUBDIR})",
    )
    parser.add_argument(
        "--keep",
        type=int,
        default=int(os.getenv("PBI_LOGS_RETENTION_KEEP", DEFAULT_KEEP)),
        help=f"how many past runs to keep (default: {DEFAULT_KEEP})",
    )
    args = parser.parse_args(argv)
    written = retain_logs(args.logs_dir, args.retention_root, args.keep)
    return 0 if written else 1


if __name__ == "__main__":
    sys.exit(main())

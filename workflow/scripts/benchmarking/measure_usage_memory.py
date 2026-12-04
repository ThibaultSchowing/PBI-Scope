#!/usr/bin/env python3
"""Measure what it costs to *use* a finished build, rather than to make one.

The rest of the benchmarking harness measures the build: per-stage wall time and
peak memory while the pipeline runs. That answers "what machine builds this?",
but most users consume a release instead, and for them the question is "what
machine reads this?" — a much smaller number, and one worth stating separately
so the build's 82 GiB peak is not mistaken for a requirement to query the data.

Three cumulative stages, each reporting the peak memory of this process *so
far*, so the figures read as "database only", "database + phage sequences",
"database + phage sequences + protein sequences":

``database``
    Open the DuckDB file read-only, count ``fact_phages`` and read a page of
    ``phage_host_associations`` with its metadata. This is the metadata-only
    workload: filtering, counting, building a candidate pair list.
``phage_index``
    Additionally open the merged phage FASTA through its lookup table, so that
    any genome can be fetched at once. Costs one pass over the ``.fai`` index.
``protein_index``
    Additionally open the merged protein FASTA the same way. This is the
    expensive one: a real build holds ~70 million protein records, and the
    in-memory index for them dominates everything else here.

    python3 workflow/scripts/benchmarking/measure_usage_memory.py \\
        --output pipeline_logs/benchmarks/usage_memory.json

Read-only: it opens the built product and reads from it, and writes only its own
JSON report. Peak memory is this process's own high-water mark
(``ru_maxrss``), which is cumulative and never decreases, so the stages must be
read as totals and are reported in the order above.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import time
from pathlib import Path

STAGES = ("database", "phage_index", "protein_index")

DATA_PATH = os.environ.get("DATA_PATH", "/data/processed")


def _peak_gib() -> float:
    """Peak RSS of this process so far. ru_maxrss is KiB on Linux."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024 / 1024


def measure_database(db_path: str, rows: int) -> dict:
    import duckdb

    started = time.perf_counter()
    con = duckdb.connect(db_path, read_only=True)
    try:
        records = con.execute("SELECT COUNT(*) FROM fact_phages").fetchone()[0]
        page = con.execute(
            f"SELECT * FROM phage_host_associations LIMIT {int(rows)}"
        ).fetchdf()
    finally:
        con.close()
    return {
        "stage": "database",
        "peak_gib": round(_peak_gib(), 2),
        "seconds": round(time.perf_counter() - started, 1),
        "phage_records": int(records),
        "association_rows_read": int(len(page)),
    }


def measure_fasta_index(stage: str, fasta_path: str) -> dict:
    """Open a FASTA through its lookup table and read one record from it."""
    from pyfaidx import Fasta

    started = time.perf_counter()
    fasta = Fasta(fasta_path, read_long_names=True)
    keys = list(fasta.keys())
    # Touch one record, so the figure covers answering a query and not merely
    # opening the file.
    first = str(fasta[keys[0]][:100]) if keys else ""
    return {
        "stage": stage,
        "peak_gib": round(_peak_gib(), 2),
        "seconds": round(time.perf_counter() - started, 1),
        "indexed_records": len(keys),
        "sample_bases_read": len(first),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--output",
        default="pipeline_logs/benchmarks/usage_memory.json",
        help="JSON report to write (default %(default)s)",
    )
    parser.add_argument(
        "--db",
        default=f"{DATA_PATH}/databases/phage_database_optimized.duckdb",
        help="DuckDB file to query (default %(default)s)",
    )
    parser.add_argument(
        "--phage-fasta",
        default=f"{DATA_PATH}/sequences/all_phages.fasta",
        help="merged phage FASTA (default %(default)s)",
    )
    parser.add_argument(
        "--protein-fasta",
        default=f"{DATA_PATH}/sequences/all_proteins.fasta",
        help="merged protein FASTA (default %(default)s)",
    )
    parser.add_argument(
        "--rows",
        type=int,
        default=1000,
        help="association rows to read in the database stage (default %(default)s)",
    )
    parser.add_argument(
        "--stage",
        action="append",
        dest="stages",
        choices=STAGES,
        help="stage to run; repeatable. Stages are cumulative, so running a "
             "later one alone does not give the same total (default: all)",
    )
    args = parser.parse_args(argv)

    stages = args.stages or list(STAGES)
    report = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "db": args.db,
        "phage_fasta": args.phage_fasta,
        "protein_fasta": args.protein_fasta,
        "cumulative": True,
        "measurements": [],
    }

    for stage in STAGES:
        if stage not in stages:
            continue
        print(f"→ {stage}")
        try:
            if stage == "database":
                measurement = measure_database(args.db, args.rows)
            elif stage == "phage_index":
                measurement = measure_fasta_index(stage, args.phage_fasta)
            else:
                measurement = measure_fasta_index(stage, args.protein_fasta)
        except Exception as exc:  # a missing file must not lose the earlier stages
            print(f"   failed: {type(exc).__name__}: {exc}")
            measurement = {"stage": stage, "error": f"{type(exc).__name__}: {exc}"}
        report["measurements"].append(measurement)
        if "error" not in measurement:
            print(f"   peak {measurement['peak_gib']} GiB after "
                  f"{measurement['seconds']}s")

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

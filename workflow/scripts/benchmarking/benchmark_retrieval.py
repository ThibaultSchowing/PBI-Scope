#!/usr/bin/env python3
"""Measure sequence-retrieval throughput, and compare access paths.

Answers the retrieval half of R1.2/R2.3: how fast can training data actually be
read out of a built product, and what does the local `pbi` package buy over the
REST API that the same product also exposes?

Four scenarios, each reporting records/s, MB/s and peak RSS:

``pbi_indexed``
    Random access to individual genomes through ``SequenceRetriever``
    (pyfaidx-indexed FASTA). The recommended high-throughput path.
``pbi_streaming``
    ``PhageHostStreamingDataset`` iterated in batches — what a PyTorch
    ``DataLoader`` does.
``api``
    The same random access over HTTP through ``APIClient``, i.e. with request
    overhead and JSON serialisation. Requires a running API.
``naive_scan``
    The baseline a user would write without an index: scan the merged FASTA
    from the start for each requested record. This is the honest comparator for
    the "indexed access matters" claim, and it is deliberately not run with the
    same sample size (see ``--naive-records``).

    python3 workflow/scripts/benchmarking/benchmark_retrieval.py \\
        --output pipeline_logs/benchmarks/retrieval_throughput.json \\
        --db /data/processed/databases/phage_database_optimized.duckdb \\
        --phage-fasta /data/processed/sequences/all_phages.fasta \\
        --records 2000 --scenario pbi_indexed --scenario pbi_streaming

Read-only; it only reads the built product. Sampling is seeded
(``--seed``, default 42) so a repeated run draws the same records.
"""

from __future__ import annotations

import argparse
import json
import os
import random
import resource
import time
from pathlib import Path
from typing import Callable, Optional

SCENARIOS = ("pbi_indexed", "pbi_streaming", "api", "naive_scan")


def _peak_rss_bytes() -> int:
    """Peak RSS of this process. ru_maxrss is KiB on Linux."""
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024


class Timer:
    def __init__(self) -> None:
        self.wall = 0.0
        self.cpu = 0.0

    def __enter__(self) -> "Timer":
        self._w = time.perf_counter()
        self._c = time.process_time()
        return self

    def __exit__(self, *exc) -> None:
        self.wall = time.perf_counter() - self._w
        self.cpu = time.process_time() - self._c


def _result(name: str, n: int, nbytes: int, timer: Timer, extra: Optional[dict] = None) -> dict:
    out = {
        "scenario": name,
        "records": n,
        "bytes": nbytes,
        "megabytes": round(nbytes / 1024 ** 2, 2),
        "wall_seconds": round(timer.wall, 3),
        "cpu_seconds": round(timer.cpu, 3),
        "records_per_second": round(n / timer.wall, 1) if timer.wall > 0 else None,
        # The unindexed baseline runs well below 1 record/s, where the rounded
        # rate above degenerates to 0.0. Seconds per record is the figure that
        # still means something at both ends of the range.
        "seconds_per_record": round(timer.wall / n, 4) if n > 0 else None,
        "megabytes_per_second": round(nbytes / 1024 ** 2 / timer.wall, 2) if timer.wall > 0 else None,
        "peak_rss_bytes": _peak_rss_bytes(),
        "peak_rss_gib": round(_peak_rss_bytes() / 1024 ** 3, 3),
    }
    if extra:
        out.update(extra)
    return out


def sample_phage_ids(db_path: str, n: int, seed: int) -> list[str]:
    """Draw ``n`` phage IDs that have a host link, deterministically."""
    import duckdb

    conn = duckdb.connect(db_path, read_only=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT Phage_ID FROM phage_host_associations ORDER BY Phage_ID"
        ).fetchall()
    finally:
        conn.close()
    ids = [r[0] for r in rows]
    if not ids:
        raise SystemExit("ERROR: phage_host_associations returned no rows")
    rng = random.Random(seed)
    if n >= len(ids):
        return ids
    return rng.sample(ids, n)


def run_pbi_indexed(args, phage_ids: list[str]) -> dict:
    from pbi.sequence_retrieval import SequenceRetriever

    retriever = SequenceRetriever(
        db_path=args.db,
        phage_fasta_path=args.phage_fasta,
        protein_fasta_path=args.protein_fasta,
        host_fasta_path=args.host_fasta,
        host_mapping_path=args.host_mapping,
        preload=False,
    )
    try:
        nbytes = 0
        n = 0
        with Timer() as t:
            for pid in phage_ids:
                try:
                    seq = retriever.get_phage_genome(pid)
                except KeyError:
                    continue
                nbytes += len(seq)
                n += 1
        return _result("pbi_indexed", n, nbytes, t,
                       {"misses": len(phage_ids) - n})
    finally:
        retriever.close()


def run_pbi_streaming(args, _phage_ids: list[str]) -> dict:
    from pbi.streaming_dataset import PhageHostStreamingDataset

    dataset = PhageHostStreamingDataset(
        db_path=args.db,
        phage_fasta_path=args.phage_fasta,
        host_fasta_path=args.host_fasta,
        host_mapping_path=args.host_mapping,
        batch_size=args.batch_size,
        host_evidence=args.host_evidence or None,
    )
    nbytes = 0
    phage_bytes = 0
    n = 0
    with Timer() as t:
        for item in dataset:
            # The dataset yields Phage_Sequence / Host_Sequence; a training
            # sample is both, so both count toward the throughput a DataLoader
            # actually sees.
            phage_seq = item.get("Phage_Sequence") or ""
            host_seq = item.get("Host_Sequence") or ""
            phage_bytes += len(phage_seq)
            nbytes += len(phage_seq) + len(host_seq)
            n += 1
            if n >= args.records:
                break
    return _result("pbi_streaming", n, nbytes, t,
                   {"batch_size": args.batch_size,
                    "host_evidence": args.host_evidence or None,
                    "phage_megabytes": round(phage_bytes / 1024 ** 2, 2),
                    "note": "bytes counted are phage + host sequence per sample"})


def run_api(args, phage_ids: list[str]) -> dict:
    from pbi.api_client import APIClient

    client = APIClient(base_url=args.api_url)
    try:
        nbytes = 0
        n = 0
        misses = 0
        with Timer() as t:
            for pid in phage_ids:
                seq = client.get_phage_genome(pid)
                if not seq:
                    misses += 1
                    continue
                nbytes += len(seq if isinstance(seq, str) else "".join(seq))
                n += 1
        return _result("api", n, nbytes, t,
                       {"misses": misses, "api_url": args.api_url})
    finally:
        client.close()


def run_naive_scan(args, phage_ids: list[str]) -> dict:
    """Baseline: no index — re-scan the FASTA for every requested record.

    Deliberately limited to ``--naive-records`` records, because a full scan per
    record over the merged FASTA takes minutes; the per-record figure is what
    matters and is reported alongside the sample size used.
    """
    wanted = phage_ids[: args.naive_records]
    path = Path(args.phage_fasta)
    nbytes = 0
    n = 0
    scanned_bytes = 0
    with Timer() as t:
        for pid in wanted:
            target = pid
            found: list[str] = []
            capturing = False
            with open(path, "r") as fh:
                for line in fh:
                    scanned_bytes += len(line)
                    if line.startswith(">"):
                        if capturing:
                            break
                        capturing = line[1:].split()[0] == target
                    elif capturing:
                        found.append(line.strip())
            if found:
                seq = "".join(found)
                nbytes += len(seq)
                n += 1
    return _result("naive_scan", n, nbytes, t,
                   {"requested": len(wanted),
                    "bytes_scanned": scanned_bytes,
                    "fasta_bytes": path.stat().st_size if path.exists() else None,
                    "note": f"no index: one full-file scan per record over a "
                            f"{path.stat().st_size / 1024 ** 3:.1f} GiB FASTA, run on "
                            f"{len(wanted)} records vs {args.records} for the other "
                            f"scenarios. Repeated scans benefit from page cache, so "
                            f"this figure flatters the baseline."
                            if path.exists() else "no index: full-file scan per record"})


RUNNERS: dict[str, Callable] = {
    "pbi_indexed": run_pbi_indexed,
    "pbi_streaming": run_pbi_streaming,
    "api": run_api,
    "naive_scan": run_naive_scan,
}


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", required=True)
    parser.add_argument("--db", default=os.path.join(
        os.environ.get("DATA_PATH", "/data/processed"), "databases",
        "phage_database_optimized.duckdb"))
    parser.add_argument("--phage-fasta", default=os.path.join(
        os.environ.get("DATA_PATH", "/data/processed"), "sequences", "all_phages.fasta"))
    parser.add_argument("--protein-fasta", default=os.path.join(
        os.environ.get("DATA_PATH", "/data/processed"), "sequences", "all_proteins.fasta"),
        help="SequenceRetriever requires it even when only genomes are read")
    parser.add_argument("--host-fasta", default=None)
    parser.add_argument("--host-mapping", default=None,
                        help="host_fasta_mapping.json — the per-host FASTA index the "
                             "pipeline writes; needed for host sequences, since there "
                             "is no single merged hosts FASTA")
    parser.add_argument("--records", type=int, default=2000,
                        help="records per scenario (default 2000)")
    parser.add_argument("--naive-records", type=int, default=3,
                        help="records for the unindexed baseline (default 3). Each one "
                             "costs a full pass over the merged FASTA, which is ~50 GB "
                             "on a real build, so this is deliberately tiny")
    parser.add_argument("--batch-size", type=int, default=1000)
    parser.add_argument("--api-url", default=os.environ.get("PBI_API_URL", "http://localhost:8000"))
    parser.add_argument("--host-evidence", action="append", default=[],
                        help="restrict the streaming scenario to these evidence "
                             "values; repeatable")
    parser.add_argument("--scenario", action="append", dest="scenarios",
                        choices=SCENARIOS,
                        help="scenario to run; repeatable (default: all but 'api')")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--repeats", type=int, default=1,
                        help="run each scenario this many times and keep every "
                             "measurement (default 1)")
    args = parser.parse_args(argv)

    scenarios = args.scenarios or ["pbi_indexed", "pbi_streaming", "naive_scan"]
    phage_ids = sample_phage_ids(args.db, args.records, args.seed)
    print(f"Sampled {len(phage_ids):,} phage IDs (seed {args.seed})")

    report = {
        "measured_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "db": args.db,
        "phage_fasta": args.phage_fasta,
        "seed": args.seed,
        "requested_records": args.records,
        "measurements": [],
    }
    for scenario in scenarios:
        for repeat in range(args.repeats):
            print(f"→ {scenario} (run {repeat + 1}/{args.repeats})")
            try:
                measurement = RUNNERS[scenario](args, phage_ids)
            except Exception as exc:  # a missing API or FASTA must not lose the rest
                print(f"   failed: {type(exc).__name__}: {exc}")
                measurement = {"scenario": scenario, "error": f"{type(exc).__name__}: {exc}"}
            measurement["repeat"] = repeat + 1
            report["measurements"].append(measurement)
            if "error" not in measurement:
                print(f"   {measurement['records']:,} records in "
                      f"{measurement['wall_seconds']}s → "
                      f"{measurement['records_per_second']} rec/s, "
                      f"{measurement['megabytes_per_second']} MB/s")

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Aggregate benchmark artefacts into one table for the manuscript supplement.

Reads whatever is present and reports what is missing rather than failing:

* per-rule TSVs written by Snakemake's ``benchmark:`` directive
  (``<benchmark_dir>/**/*.tsv``), grouped by rule, summing wall time over a
  rule's jobs and taking the max of their peak RSS;
* the whole-run sampler TSV, for peak *concurrent* memory and CPU;
* the environment description and disk-footprint JSONs;
* the retrieval-throughput JSON.

Outputs a tidy CSV (one row per measurement) and a Markdown summary ready to
paste into the supplement.

    python3 workflow/scripts/benchmarking/aggregate_benchmarks.py \\
        --benchmark-dir pipeline_logs/benchmarks \\
        --output-csv pipeline_logs/benchmarks/benchmark_summary.csv \\
        --output-markdown pipeline_logs/benchmarks/benchmark_summary.md

Note on summing: a rule's jobs may run concurrently, so the summed wall time is
the *work* a rule represents, not the elapsed time it occupied. Elapsed
pipeline time comes from the sampler (or Snakemake's ``--stats``), and the two
are reported separately on purpose.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
import time
from pathlib import Path
from typing import Optional

# Columns Snakemake writes; older versions omit the later ones.
BENCH_NUMERIC = ("s", "max_rss", "max_vms", "max_uss", "max_pss",
                 "io_in", "io_out", "mean_load", "cpu_time")


def _f(value: str) -> Optional[float]:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) else f


def read_rule_benchmarks(benchmark_dir: Path) -> list[dict]:
    """One row per rule, aggregated over its jobs."""
    per_rule: dict[str, dict] = {}
    for tsv in sorted(benchmark_dir.rglob("*.tsv")):
        if tsv.name == "run_resource_samples.tsv":
            continue
        rel = tsv.relative_to(benchmark_dir)
        # benchmarks/<rule>.tsv or benchmarks/<rule>/<wildcards...>.tsv
        rule = rel.parts[0] if len(rel.parts) > 1 else rel.stem
        try:
            with open(tsv, newline="") as fh:
                rows = list(csv.DictReader(fh, delimiter="\t"))
        except OSError:
            continue
        for row in rows:
            # --benchmark-extended records the rule name in the file; trust it
            # over the path when it is there.
            rule = (row.get("rule_name") or "").strip() or rule
            entry = per_rule.setdefault(rule, {
                "rule": rule, "jobs": 0, "wall_seconds_sum": 0.0,
                "wall_seconds_max": 0.0, "max_rss_mib": 0.0,
                "cpu_seconds_sum": 0.0, "io_in_mib": 0.0, "io_out_mib": 0.0,
            })
            entry["jobs"] += 1
            s = _f(row.get("s", "")) or 0.0
            entry["wall_seconds_sum"] += s
            entry["wall_seconds_max"] = max(entry["wall_seconds_max"], s)
            entry["max_rss_mib"] = max(entry["max_rss_mib"], _f(row.get("max_rss", "")) or 0.0)
            entry["cpu_seconds_sum"] += _f(row.get("cpu_time", "")) or 0.0
            entry["io_in_mib"] += _f(row.get("io_in", "")) or 0.0
            entry["io_out_mib"] += _f(row.get("io_out", "")) or 0.0
    rows = list(per_rule.values())
    for row in rows:
        row["wall_hours_sum"] = round(row["wall_seconds_sum"] / 3600, 3)
        row["max_rss_gib"] = round(row["max_rss_mib"] / 1024, 3)
        for key in ("wall_seconds_sum", "wall_seconds_max", "cpu_seconds_sum",
                    "io_in_mib", "io_out_mib", "max_rss_mib"):
            row[key] = round(row[key], 2)
    rows.sort(key=lambda r: r["wall_seconds_sum"], reverse=True)
    return rows


def read_sampler(path: Path) -> Optional[dict]:
    """Peak concurrent memory and CPU from the sampler TSV."""
    if not path.exists():
        return None
    peaks = {k: 0.0 for k in ("rss_bytes", "cgroup_memory_peak_bytes",
                              "container_memory_anon_bytes",
                              "container_memory_working_set_bytes",
                              "container_memory_current_bytes",
                              "container_memory_peak_bytes")}
    peak_cpu = 0.0
    elapsed = 0.0
    n = 0
    cpu_values: list[float] = []
    with open(path, newline="") as fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            n += 1
            for key in peaks:
                peaks[key] = max(peaks[key], _f(row.get(key, "")) or 0.0)
            # prefer the container's CPU when it was measured: the host-side
            # figure is the docker client's, which is noise.
            cpu = _f(row.get("container_cpu_percent", ""))
            if cpu is None:
                cpu = _f(row.get("cpu_percent", ""))
            if cpu is not None:
                cpu_values.append(cpu)
                peak_cpu = max(peak_cpu, cpu)
            elapsed = max(elapsed, _f(row.get("elapsed_s", "")) or 0.0)
    if not n:
        return None

    def _gib(key: str) -> Optional[float]:
        return round(peaks[key] / 1024 ** 3, 2) if peaks[key] else None

    return {
        "samples": n,
        "elapsed_seconds": round(elapsed, 1),
        "elapsed_hours": round(elapsed / 3600, 2),
        "peak_concurrent_rss_bytes": int(peaks["rss_bytes"]),
        "peak_concurrent_rss_gib": round(peaks["rss_bytes"] / 1024 ** 3, 2),
        "peak_cgroup_memory_gib": _gib("cgroup_memory_peak_bytes"),
        # The honest memory answer, three ways (see sample_resources.py):
        "peak_container_anon_gib": _gib("container_memory_anon_bytes"),
        "peak_container_working_set_gib": _gib("container_memory_working_set_bytes"),
        "peak_container_charged_gib": _gib("container_memory_peak_bytes")
                                      or _gib("container_memory_current_bytes"),
        "peak_cpu_percent": round(peak_cpu, 1),
        "mean_cpu_percent": round(sum(cpu_values) / len(cpu_values), 1) if cpu_values else None,
    }


# Snakemake announces each job as a timestamped block ("[Tue Dec  2 13:19:03
# 2026]" then "rule <name>:" ... "jobid: <n>") and later a completion line
# naming that jobid. Parsing the pair recovers wall time for the rules that
# cannot carry a benchmark directive (those with `cache: True`).
_TIMESTAMP_RE = re.compile(r"^\[(\w{3} \w{3} +\d+ \d{2}:\d{2}:\d{2} \d{4})\]\s*$")
_RULE_RE = re.compile(r"^(?:local)?rule (\w+):\s*$")
_JOBID_RE = re.compile(r"^\s+jobid: (\d+)\s*$")
_FINISHED_RE = re.compile(
    r"^Finished (?:job|jobid:)\s*(\d+)\.?"
    r"(?:\s*\((?:Rule|rule):\s*(\w+)\))?"
    # No end anchor on purpose. Snakemake writes this line to the same stream
    # as the shell commands it runs, so a download's progress output can be
    # glued onto the end of it:
    #   "Finished jobid: 422 (Rule: download_gff3)..."
    # Anchoring to end-of-line dropped 10 of 448 completions in the 2026-12-02
    # build, leaving three download rules reported as 23 of 26 jobs with the
    # remainder counted "unfinished". Losing a real completion is worse than
    # tolerating trailing noise.
    r".*$")
_LOG_TIME_FORMAT = "%a %b %d %H:%M:%S %Y"


def read_snakemake_log(path: Path) -> list[dict]:
    """Per-rule wall times parsed from a captured Snakemake log.

    Returns one row per rule, in the same shape as the benchmark rows but
    marked ``source='log'``. Jobs whose completion line never arrives (a failed
    or interrupted run) are counted as ``unfinished`` rather than guessed at.
    """
    if not path.exists():
        return []
    try:
        lines = path.read_text(errors="replace").splitlines()
    except OSError:
        return []

    pending_time: Optional[float] = None
    current_rule: Optional[str] = None
    starts: dict[str, tuple[str, float]] = {}   # jobid -> (rule, epoch)
    per_rule: dict[str, dict] = {}

    for line in lines:
        m = _TIMESTAMP_RE.match(line)
        if m:
            try:
                pending_time = time.mktime(time.strptime(m.group(1), _LOG_TIME_FORMAT))
            except ValueError:
                pending_time = None
            continue
        m = _RULE_RE.match(line)
        if m:
            current_rule = m.group(1)
            continue
        m = _JOBID_RE.match(line)
        if m and current_rule and pending_time is not None:
            starts[m.group(1)] = (current_rule, pending_time)
            current_rule = None
            continue
        m = _FINISHED_RE.match(line)
        if m and pending_time is not None:
            start = starts.pop(m.group(1), None)
            if start is None:
                continue
            rule, started_at = start
            # Snakemake names the rule on the completion line in recent
            # versions; prefer it over the jobid mapping.
            if m.group(2):
                rule = m.group(2)
            entry = per_rule.setdefault(rule, {
                "rule": rule, "jobs": 0, "wall_seconds_sum": 0.0,
                "wall_seconds_max": 0.0, "unfinished": 0, "source": "log",
            })
            elapsed = max(pending_time - started_at, 0.0)
            entry["jobs"] += 1
            entry["wall_seconds_sum"] += elapsed
            entry["wall_seconds_max"] = max(entry["wall_seconds_max"], elapsed)

    for rule, started_at in starts.values():
        entry = per_rule.setdefault(rule, {
            "rule": rule, "jobs": 0, "wall_seconds_sum": 0.0,
            "wall_seconds_max": 0.0, "unfinished": 0, "source": "log",
        })
        entry["unfinished"] += 1

    rows = list(per_rule.values())
    for row in rows:
        row["wall_seconds_sum"] = round(row["wall_seconds_sum"], 1)
        row["wall_seconds_max"] = round(row["wall_seconds_max"], 1)
    rows.sort(key=lambda r: r["wall_seconds_sum"], reverse=True)
    return rows


def _load_json(path: Path) -> Optional[dict]:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None


def write_csv(path: Path, rule_rows: list[dict], sampler: Optional[dict],
              retrieval: Optional[dict], footprint: Optional[dict],
              log_rows: Optional[list[dict]] = None) -> None:
    """Tidy long format: section, item, metric, value, unit."""
    out_rows = []
    for row in rule_rows:
        for metric, unit in (("jobs", "count"), ("wall_seconds_sum", "s"),
                             ("wall_seconds_max", "s"), ("max_rss_gib", "GiB"),
                             ("cpu_seconds_sum", "s"), ("io_in_mib", "MiB"),
                             ("io_out_mib", "MiB")):
            out_rows.append({"section": "rule", "item": row["rule"],
                             "metric": metric, "value": row[metric], "unit": unit})
    benchmarked = {r["rule"] for r in rule_rows}
    for row in (log_rows or []):
        if row["rule"] in benchmarked:
            continue
        for metric in ("jobs", "wall_seconds_sum", "wall_seconds_max", "unfinished"):
            out_rows.append({"section": "rule_from_log", "item": row["rule"],
                             "metric": metric, "value": row[metric], "unit": ""})
    if sampler:
        for metric, value in sampler.items():
            out_rows.append({"section": "run", "item": "whole_pipeline",
                             "metric": metric, "value": value, "unit": ""})
    if footprint:
        for path_name, entry in (footprint.get("paths") or {}).items():
            if entry.get("exists"):
                out_rows.append({"section": "disk", "item": path_name,
                                 "metric": "apparent_gib",
                                 "value": entry["apparent_gib"], "unit": "GiB"})
                out_rows.append({"section": "disk", "item": path_name,
                                 "metric": "files", "value": entry["files"],
                                 "unit": "count"})
        total = footprint.get("total") or {}
        for metric, value in total.items():
            out_rows.append({"section": "disk", "item": "total",
                             "metric": metric, "value": value, "unit": ""})
    if retrieval:
        for m in retrieval.get("measurements", []):
            if "error" in m:
                out_rows.append({"section": "retrieval", "item": m["scenario"],
                                 "metric": "error", "value": m["error"], "unit": ""})
                continue
            for metric in ("records", "records_per_second", "megabytes_per_second",
                           "wall_seconds", "peak_rss_gib"):
                out_rows.append({"section": "retrieval", "item": m["scenario"],
                                 "metric": metric, "value": m.get(metric), "unit": ""})

    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["section", "item", "metric", "value", "unit"])
        writer.writeheader()
        writer.writerows(out_rows)


def _md_table(header: list[str], rows: list[list]) -> str:
    out = ["| " + " | ".join(header) + " |",
           "|" + "|".join("---" for _ in header) + "|"]
    for row in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in row) + " |")
    return "\n".join(out)


def _retrieval_rate(measurement: dict) -> tuple[str, str]:
    """Readable (records/s, seconds/record) for one retrieval measurement.

    Recomputed from the raw wall time rather than reusing the stored
    ``records_per_second``, which is rounded to one decimal: the unindexed
    baseline runs at ~0.004 records/s and would otherwise print as a
    meaningless "0.0". Seconds per record is the figure that actually
    communicates the baseline, so it gets its own column.
    """
    wall = measurement.get("wall_seconds")
    n = measurement.get("records")
    if not wall or not n:
        stored = measurement.get("records_per_second")
        return (f"{stored}" if stored is not None else "—", "—")
    rate = n / wall
    if rate >= 10:
        rate_str = f"{rate:,.1f}"
    elif rate >= 1:
        rate_str = f"{rate:.2f}"
    else:
        rate_str = f"{rate:.3g}"
    return rate_str, f"{wall / n:,.3g}"


def write_markdown(path: Path, rule_rows: list[dict], sampler: Optional[dict],
                   retrieval: Optional[dict], footprint: Optional[dict],
                   environment: Optional[dict], top_n: int,
                   log_rows: Optional[list[dict]] = None) -> None:
    parts: list[str] = ["# PBI-Scope benchmark summary", ""]
    missing: list[str] = []

    if environment:
        cpu = environment.get("cpu", {})
        mem = environment.get("memory", {})
        storage = environment.get("storage", {})
        sw = environment.get("software", {})
        parts += ["## Machine", "",
                  _md_table(["Property", "Value"], [
                      ["CPU", cpu.get("model")],
                      ["Logical cores", cpu.get("logical_cores")],
                      ["Physical cores", cpu.get("physical_cores")],
                      ["RAM", f"{mem.get('total_gib')} GiB"],
                      ["Storage", f"{storage.get('storage_type')} "
                                  f"({storage.get('filesystem')})"],
                      ["Kernel", sw.get("kernel")],
                      ["Snakemake", sw.get("snakemake")],
                      ["DuckDB", sw.get("duckdb")],
                      ["PBI-Scope", sw.get("pbi")],
                  ]), ""]
    else:
        missing.append("environment description")

    if sampler:
        in_container = sampler.get("peak_container_working_set_gib") is not None
        rows = [["Wall-clock time", f"{sampler['elapsed_hours']} h"]]
        if in_container:
            rows += [
                ["**Peak memory — working set**",
                 f"**{sampler['peak_container_working_set_gib']} GiB**"],
                ["Peak memory — anonymous pages",
                 None if sampler.get("peak_container_anon_gib") is None
                 else f"{sampler['peak_container_anon_gib']} GiB"],
                ["Peak memory — charged incl. page cache",
                 None if sampler.get("peak_container_charged_gib") is None
                 else f"{sampler['peak_container_charged_gib']} GiB"],
            ]
        else:
            rows.append(["Peak concurrent RSS",
                         f"{sampler['peak_concurrent_rss_gib']} GiB"])
            if sampler.get("peak_cgroup_memory_gib") is not None:
                rows.append(["Peak cgroup memory",
                             f"{sampler['peak_cgroup_memory_gib']} GiB"])
        rows += [["Peak CPU", f"{sampler['peak_cpu_percent']}%"],
                 ["Mean CPU", None if sampler["mean_cpu_percent"] is None
                  else f"{sampler['mean_cpu_percent']}%"],
                 ["Samples", sampler["samples"]]]
        parts += ["## Whole run", "", _md_table(["Metric", "Value"], rows), ""]
        if in_container:
            parts += [
                "> Three memory figures, because they answer different questions. "
                "**Working set** (`memory.current` less inactive file cache, what "
                "`docker stats` shows) is the figure to quote as the machine "
                "requirement. **Anonymous pages** are the true allocation and are "
                "much smaller. **Charged** includes page cache from writing "
                "hundreds of GB, so it approaches the machine's RAM without the "
                "pipeline ever needing that much — it is only what the OOM killer "
                "acts on. Per-rule peaks below are per job.", ""]
        else:
            parts += [
                "> Peak concurrent RSS is the peak of the summed process tree, which is "
                "the machine's actual requirement; per-rule peaks below are per job.", ""]
    else:
        missing.append("whole-run sampler")

    if rule_rows:
        total_work = round(sum(r["wall_seconds_sum"] for r in rule_rows) / 3600, 2)
        parts += [f"## Per-rule cost (top {top_n} by summed wall time; "
                  f"{total_work} h of work in total)", "",
                  _md_table(["Rule", "Jobs", "Wall (sum, s)", "Wall (max job, s)",
                             "Peak RSS (GiB)", "CPU (s)"],
                            [[r["rule"], r["jobs"], r["wall_seconds_sum"],
                              r["wall_seconds_max"], r["max_rss_gib"],
                              r["cpu_seconds_sum"]] for r in rule_rows[:top_n]]),
                  "",
                  "> Summed wall time counts work, not elapsed time: jobs of one rule may "
                  "run concurrently.", ""]
    else:
        missing.append("per-rule benchmark TSVs")

    benchmarked = {r["rule"] for r in rule_rows}
    log_only = [r for r in (log_rows or []) if r["rule"] not in benchmarked]
    if log_only:
        parts += ["## Rules timed from the Snakemake log", "",
                  _md_table(["Rule", "Jobs", "Wall (sum, s)", "Wall (max job, s)",
                             "Unfinished"],
                            [[r["rule"], r["jobs"], r["wall_seconds_sum"],
                              r["wall_seconds_max"], r["unfinished"]]
                             for r in log_only[:top_n]]),
                  "",
                  "> These rules carry `cache: True`, which Snakemake refuses to combine "
                  "with a `benchmark:` directive, so they have no memory figures. Log "
                  "timestamps have one-second resolution.", ""]
    elif log_rows is None:
        missing.append("Snakemake log (timings for the cached rules)")

    if footprint:
        rows = [[name, entry.get("apparent_gib"), f"{entry.get('files', 0):,}"]
                for name, entry in (footprint.get("paths") or {}).items()
                if entry.get("exists")]
        total = footprint.get("total") or {}
        rows.append(["**total**", total.get("apparent_gib"), f"{total.get('files', 0):,}"])
        parts += ["## Disk footprint", "",
                  _md_table(["Path", "Apparent (GiB)", "Files"], rows), ""]
    else:
        missing.append("disk footprint")

    if retrieval:
        rows = []
        for m in retrieval.get("measurements", []):
            if "error" in m:
                rows.append([m["scenario"], "—", "—", "—", "—", m["error"]])
            else:
                rate, per_record = _retrieval_rate(m)
                rows.append([m["scenario"], f"{m['records']:,}",
                             rate, per_record, m["megabytes_per_second"],
                             m.get("note", "")])
        parts += ["## Retrieval throughput", "",
                  _md_table(["Scenario", "Records", "Records/s", "s/record",
                             "MB/s", "Note"], rows), ""]
    else:
        missing.append("retrieval throughput")

    if missing:
        parts += ["## Not measured", "",
                  *[f"- {item}" for item in missing], ""]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts))


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--benchmark-dir", required=True)
    parser.add_argument("--output-csv", required=True)
    parser.add_argument("--output-markdown", required=True)
    parser.add_argument("--sampler", default=None,
                        help="sampler TSV (default: <benchmark-dir>/run_resource_samples.tsv)")
    parser.add_argument("--environment", default=None,
                        help="default: <benchmark-dir>/host_description.json")
    parser.add_argument("--footprint", default=None,
                        help="default: <benchmark-dir>/disk_footprint.json")
    parser.add_argument("--retrieval", default=None,
                        help="default: <benchmark-dir>/retrieval_throughput.json")
    parser.add_argument("--snakemake-log", default=None,
                        help="captured Snakemake output, for the timings of rules "
                             "that cannot carry a benchmark directive")
    parser.add_argument("--top", type=int, default=15,
                        help="rules listed in the Markdown table (default 15)")
    args = parser.parse_args(argv)

    bdir = Path(args.benchmark_dir)
    sampler = read_sampler(Path(args.sampler) if args.sampler
                           else bdir / "run_resource_samples.tsv")
    environment = _load_json(Path(args.environment) if args.environment
                             else bdir / "host_description.json")
    footprint = _load_json(Path(args.footprint) if args.footprint
                           else bdir / "disk_footprint.json")
    retrieval = _load_json(Path(args.retrieval) if args.retrieval
                           else bdir / "retrieval_throughput.json")
    rule_rows = read_rule_benchmarks(bdir) if bdir.exists() else []
    log_rows = (read_snakemake_log(Path(args.snakemake_log))
                if args.snakemake_log else None)

    write_csv(Path(args.output_csv), rule_rows, sampler, retrieval, footprint, log_rows)
    write_markdown(Path(args.output_markdown), rule_rows, sampler, retrieval,
                   footprint, environment, args.top, log_rows)

    extra = f" (+{len(log_rows)} from the log)" if log_rows else ""
    print(f"{len(rule_rows)} rules aggregated{extra} → "
          f"{args.output_csv}, {args.output_markdown}")
    if not rule_rows:
        print("  (no per-rule benchmark TSVs found — has the pipeline run since "
              "the benchmark directives were added?)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

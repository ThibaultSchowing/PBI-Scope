"""Tests for the benchmarking instrumentation (R1.2 / R2.3).

Covers the pure-Python parts that can be checked without a pipeline run:
aggregation of per-rule benchmark TSVs, the sampler's row format and peak
extraction, disk measurement, the environment description, and the contract
that every substantive pipeline rule carries a `benchmark:` directive.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
BENCH_SCRIPTS = REPO_ROOT / "workflow" / "scripts" / "benchmarking"
RULES_DIR = REPO_ROOT / "workflow" / "rules"

sys.path.insert(0, str(BENCH_SCRIPTS))

import aggregate_benchmarks as agg  # noqa: E402
import describe_environment as describe  # noqa: E402
import measure_disk_footprint as footprint  # noqa: E402
import measure_usage_memory as usage  # noqa: E402
import sample_resources as sampler  # noqa: E402


BENCH_HEADER = ("s\th:m:s\tmax_rss\tmax_vms\tmax_uss\tmax_pss\t"
                "io_in\tio_out\tmean_load\tcpu_time\n")


def _write_bench(path: Path, s: float, max_rss: str = "512.0",
                 cpu_time: str = "10.0") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(BENCH_HEADER +
                    f"{s}\t0:00:0{int(s) % 10}\t{max_rss}\t1024.0\tnan\tnan\t"
                    f"1.0\t2.0\t0.9\t{cpu_time}\n")


# ---------------------------------------------------------------- aggregation

class TestRuleBenchmarks:
    def test_flat_and_nested_tsvs_group_by_rule(self, tmp_path):
        _write_bench(tmp_path / "create_duckdb.tsv", 12.5)
        _write_bench(tmp_path / "download_tsv" / "phage_metadata" / "RefSeq.tsv", 3.0)
        _write_bench(tmp_path / "download_tsv" / "phage_metadata" / "MetaVR.tsv", 5.0)

        rows = {r["rule"]: r for r in agg.read_rule_benchmarks(tmp_path)}
        assert set(rows) == {"create_duckdb", "download_tsv"}
        assert rows["download_tsv"]["jobs"] == 2
        # summed work, and the largest single job, reported separately
        assert rows["download_tsv"]["wall_seconds_sum"] == 8.0
        assert rows["download_tsv"]["wall_seconds_max"] == 5.0

    def test_sorted_by_cost_and_rss_converted_to_gib(self, tmp_path):
        _write_bench(tmp_path / "cheap.tsv", 1.0, max_rss="1024.0")
        _write_bench(tmp_path / "expensive.tsv", 100.0, max_rss="2048.0")

        rows = agg.read_rule_benchmarks(tmp_path)
        assert [r["rule"] for r in rows] == ["expensive", "cheap"]
        assert rows[0]["max_rss_gib"] == 2.0

    def test_peak_rss_is_max_not_sum_across_jobs(self, tmp_path):
        """A rule's memory requirement is its worst job, not their total."""
        _write_bench(tmp_path / "r" / "a.tsv", 1.0, max_rss="1024.0")
        _write_bench(tmp_path / "r" / "b.tsv", 1.0, max_rss="3072.0")

        row = agg.read_rule_benchmarks(tmp_path)[0]
        assert row["max_rss_gib"] == 3.0

    def test_nan_and_missing_columns_do_not_crash(self, tmp_path):
        p = tmp_path / "partial.tsv"
        p.write_text("s\tmax_rss\n7.0\tnan\n")
        row = agg.read_rule_benchmarks(tmp_path)[0]
        assert row["wall_seconds_sum"] == 7.0
        assert row["max_rss_gib"] == 0.0

    def test_sampler_file_is_not_mistaken_for_a_rule(self, tmp_path):
        (tmp_path / "run_resource_samples.tsv").write_text("timestamp\n")
        _write_bench(tmp_path / "real_rule.tsv", 1.0)
        assert [r["rule"] for r in agg.read_rule_benchmarks(tmp_path)] == ["real_rule"]


class TestRuleNameColumn:
    """`--benchmark-extended` records the rule name; prefer it over the path."""

    def test_rule_name_column_wins_over_the_path(self, tmp_path):
        p = tmp_path / "wrong_dir_name" / "job.tsv"
        p.parent.mkdir(parents=True)
        p.write_text("s\tmax_rss\trule_name\n4.0\t128.0\treal_rule_name\n")
        rows = agg.read_rule_benchmarks(tmp_path)
        assert [r["rule"] for r in rows] == ["real_rule_name"]

    def test_blank_rule_name_falls_back_to_the_path(self, tmp_path):
        p = tmp_path / "from_path.tsv"
        p.write_text("s\tmax_rss\trule_name\n4.0\t128.0\t\n")
        assert [r["rule"] for r in agg.read_rule_benchmarks(tmp_path)] == ["from_path"]


class TestSnakemakeLogParser:
    """Rules with `cache: True` cannot be benchmarked, so their timings come
    from the log. Format as emitted by Snakemake 9."""

    LOG = """Building DAG of jobs...
[Wed Dec  2 13:21:00 2026]
localrule download_gff3:
    output: /data/processed/gff3/RefSeq.gff3
    jobid: 48
    threads: 1

[Wed Dec  2 13:21:23 2026]
Finished jobid: 48 (Rule: download_gff3)
[Wed Dec  2 13:21:30 2026]
rule download_phage_fasta:
    jobid: 45
[Wed Dec  2 13:21:45 2026]
Finished jobid: 45 (Rule: download_phage_fasta)
[Wed Dec  2 13:22:00 2026]
localrule download_gff3:
    jobid: 49
[Wed Dec  2 13:22:10 2026]
Finished jobid: 49 (Rule: download_gff3)
"""

    def _parse(self, tmp_path, text=None):
        p = tmp_path / "snakemake.log"
        p.write_text(text if text is not None else self.LOG)
        return {r["rule"]: r for r in agg.read_snakemake_log(p)}

    def test_wall_time_per_rule_from_timestamps(self, tmp_path):
        rows = self._parse(tmp_path)
        assert rows["download_gff3"]["jobs"] == 2
        assert rows["download_gff3"]["wall_seconds_sum"] == 33.0  # 23 + 10
        assert rows["download_gff3"]["wall_seconds_max"] == 23.0
        assert rows["download_phage_fasta"]["wall_seconds_sum"] == 15.0

    def test_progress_output_glued_onto_the_completion_line(self, tmp_path):
        """Snakemake shares stdout with the commands it runs.

        wget's dot progress gets appended to the completion line, exactly as
        observed in the 2026-12-02 build. Anchoring the pattern to end-of-line
        dropped 10 of 448 completions there and reported three download rules
        as "23 of 26 jobs, 3 unfinished", which understated their wall time.
        """
        text = """[Wed Dec  2 13:21:00 2026]
localrule download_gff3:
    jobid: 48
[Wed Dec  2 13:21:23 2026]
Finished jobid: 48 (Rule: download_gff3)...
[Wed Dec  2 13:22:00 2026]
rule download_protein_fasta:
    jobid: 50
[Wed Dec  2 13:22:30 2026]
Finished jobid: 50 (Rule: download_protein_fasta) .....
"""
        rows = self._parse(tmp_path, text)
        assert rows["download_gff3"]["jobs"] == 1
        assert rows["download_gff3"]["unfinished"] == 0
        assert rows["download_gff3"]["wall_seconds_sum"] == 23.0
        assert rows["download_protein_fasta"]["jobs"] == 1
        assert rows["download_protein_fasta"]["unfinished"] == 0
        assert rows["download_protein_fasta"]["wall_seconds_sum"] == 30.0

    def test_unfinished_jobs_are_counted_not_guessed(self, tmp_path):
        text = self.LOG + """[Wed Dec  2 13:23:00 2026]
rule create_duckdb:
    jobid: 60
"""
        rows = self._parse(tmp_path, text)
        assert rows["create_duckdb"]["unfinished"] == 1
        assert rows["create_duckdb"]["jobs"] == 0
        assert rows["create_duckdb"]["wall_seconds_sum"] == 0.0

    def test_missing_log_is_not_an_error(self, tmp_path):
        assert agg.read_snakemake_log(tmp_path / "absent.log") == []

    def test_report_separates_log_timings_and_notes_the_caveat(self, tmp_path):
        log_rows = [{"rule": "download_gff3", "jobs": 2, "wall_seconds_sum": 33.0,
                     "wall_seconds_max": 23.0, "unfinished": 0, "source": "log"}]
        bench_rows = [{"rule": "create_duckdb", "jobs": 1, "wall_seconds_sum": 10.0,
                       "wall_seconds_max": 10.0, "max_rss_gib": 1.0,
                       "cpu_seconds_sum": 9.0, "io_in_mib": 0.0, "io_out_mib": 0.0}]
        md = tmp_path / "s.md"
        agg.write_markdown(md, bench_rows, None, None, None, None, top_n=5,
                           log_rows=log_rows)
        text = md.read_text()
        assert "## Rules timed from the Snakemake log" in text
        assert "download_gff3" in text
        assert "no memory figures" in text

        csv_path = tmp_path / "s.csv"
        agg.write_csv(csv_path, bench_rows, None, None, None, log_rows)
        import csv as _csv
        sections = {r["section"] for r in _csv.DictReader(csv_path.open())}
        assert "rule_from_log" in sections

    def test_a_benchmarked_rule_is_not_duplicated_from_the_log(self, tmp_path):
        """A rule with real measurements must not also appear as a log row."""
        log_rows = [{"rule": "create_duckdb", "jobs": 1, "wall_seconds_sum": 11.0,
                     "wall_seconds_max": 11.0, "unfinished": 0, "source": "log"}]
        bench_rows = [{"rule": "create_duckdb", "jobs": 1, "wall_seconds_sum": 10.0,
                       "wall_seconds_max": 10.0, "max_rss_gib": 1.0,
                       "cpu_seconds_sum": 9.0, "io_in_mib": 0.0, "io_out_mib": 0.0}]
        md = tmp_path / "s.md"
        agg.write_markdown(md, bench_rows, None, None, None, None, top_n=5,
                           log_rows=log_rows)
        assert "## Rules timed from the Snakemake log" not in md.read_text()


class TestSamplerAggregation:
    def _samples(self, tmp_path, rows):
        p = tmp_path / "run_resource_samples.tsv"
        p.write_text("\t".join(sampler.COLUMNS) + "\n" + "\n".join(rows) + "\n")
        return p

    def _row(self, **values) -> str:
        return "\t".join(str(values.get(c, "")) for c in sampler.COLUMNS)

    def test_peaks_and_means(self, tmp_path):
        # elapsed, rss, cpu_percent vary; peaks must be the maxima
        rows = [
            self._row(elapsed_s=0.0, n_processes=4, rss_bytes=1073741824,
                      cpu_percent=50.0),
            self._row(elapsed_s=5.0, n_processes=8, rss_bytes=3221225472,
                      cpu_percent=150.0, cgroup_memory_peak_bytes=4294967296),
            self._row(elapsed_s=10.0, n_processes=2, rss_bytes=2147483648,
                      cpu_percent=100.0),
        ]
        got = agg.read_sampler(self._samples(tmp_path, rows))
        assert got["samples"] == 3
        assert got["elapsed_seconds"] == 10.0
        assert got["peak_concurrent_rss_gib"] == 3.0
        assert got["peak_cpu_percent"] == 150.0
        assert got["mean_cpu_percent"] == 100.0
        assert got["peak_cgroup_memory_gib"] == 4.0

    def test_container_figures_are_kept_separate_and_cpu_prefers_the_container(
            self, tmp_path):
        """The host process tree holds only the docker client, so its RSS and
        CPU must not be mistaken for the pipeline's."""
        rows = [
            self._row(elapsed_s=0.0, rss_bytes=69910528, cpu_percent=3.0,
                      container_memory_anon_bytes=385036288,
                      container_memory_working_set_bytes=16268840960,
                      container_memory_current_bytes=113482100736,
                      container_memory_peak_bytes=113489059840,
                      container_cpu_percent=1246.1),
            self._row(elapsed_s=5.0, rss_bytes=69910528, cpu_percent=2.0,
                      container_memory_anon_bytes=200000000,
                      container_memory_working_set_bytes=10000000000,
                      container_memory_current_bytes=113482100736,
                      container_memory_peak_bytes=113489059840,
                      container_cpu_percent=886.5),
        ]
        got = agg.read_sampler(self._samples(tmp_path, rows))
        assert got["peak_container_anon_gib"] == 0.36
        assert got["peak_container_working_set_gib"] == 15.15
        assert got["peak_container_charged_gib"] == 105.69
        # the client's 0.07 GiB is still recorded, but separately
        assert got["peak_concurrent_rss_gib"] == 0.07
        # CPU comes from the container, not the client's 3%
        assert got["peak_cpu_percent"] == 1246.1
        assert got["mean_cpu_percent"] == 1066.3

    def test_report_labels_the_three_memory_figures(self, tmp_path):
        summary = {"samples": 2, "elapsed_seconds": 7200.0, "elapsed_hours": 2.0,
                   "peak_concurrent_rss_bytes": 1, "peak_concurrent_rss_gib": 0.07,
                   "peak_cgroup_memory_gib": None,
                   "peak_container_anon_gib": 0.37,
                   "peak_container_working_set_gib": 16.57,
                   "peak_container_charged_gib": 106.4,
                   "peak_cpu_percent": 1246.1, "mean_cpu_percent": 1066.4}
        out = tmp_path / "s.md"
        agg.write_markdown(out, [], summary, None, None, None, top_n=5)
        text = out.read_text()
        assert "16.57 GiB" in text and "0.37 GiB" in text and "106.4 GiB" in text
        # the working set is the figure to quote, and the caveat must be there
        assert "**Peak memory — working set**" in text
        assert "page cache" in text
        # without container figures, the old wording is used instead
        host_only = {k: v for k, v in summary.items()
                     if not k.startswith("peak_container")}
        out2 = tmp_path / "s2.md"
        agg.write_markdown(out2, [], host_only, None, None, None, top_n=5)
        assert "Peak concurrent RSS" in out2.read_text()

    def test_missing_file_and_header_only_return_none(self, tmp_path):
        assert agg.read_sampler(tmp_path / "absent.tsv") is None
        p = tmp_path / "empty.tsv"
        p.write_text("\t".join(sampler.COLUMNS) + "\n")
        assert agg.read_sampler(p) is None


class TestReports:
    def test_markdown_names_what_is_missing(self, tmp_path):
        out = tmp_path / "summary.md"
        agg.write_markdown(out, [], None, None, None, None, top_n=5)
        text = out.read_text()
        assert "## Not measured" in text
        for missing in ("environment description", "whole-run sampler",
                        "per-rule benchmark TSVs", "disk footprint",
                        "retrieval throughput"):
            assert missing in text

    def test_markdown_reports_measurements_and_the_concurrency_caveat(self, tmp_path):
        rules = [{"rule": "create_duckdb", "jobs": 1, "wall_seconds_sum": 10.0,
                  "wall_seconds_max": 10.0, "max_rss_gib": 1.5,
                  "cpu_seconds_sum": 9.0}]
        sampler_summary = {"samples": 2, "elapsed_seconds": 7200.0,
                           "elapsed_hours": 2.0, "peak_concurrent_rss_bytes": 1,
                           "peak_concurrent_rss_gib": 12.5,
                           "peak_cgroup_memory_gib": None,
                           "peak_cpu_percent": 780.0, "mean_cpu_percent": 300.0}
        out = tmp_path / "summary.md"
        agg.write_markdown(out, rules, sampler_summary, None, None, None, top_n=5)
        text = out.read_text()
        assert "2.0 h" in text and "12.5 GiB" in text and "create_duckdb" in text
        # the distinction between summed work and elapsed time must be stated
        assert "not elapsed time" in text
        assert "## Not measured" in text  # footprint/retrieval still absent

    def test_sub_one_per_second_rates_stay_readable(self, tmp_path):
        """The unindexed baseline runs at ~0.004 records/s.

        Printed at the same precision as an indexed path it reads "0.0", which
        would make the comparison the supplement rests on look like a division
        by zero. The rate must keep its significant digits and seconds per
        record must be reported alongside it.
        """
        retrieval = {"measurements": [
            {"scenario": "pbi_indexed", "records": 2000, "wall_seconds": 13.257,
             "records_per_second": 150.9, "megabytes_per_second": 5.81},
            {"scenario": "naive_scan", "records": 1, "wall_seconds": 240.938,
             "records_per_second": 0.0, "megabytes_per_second": 0.0},
        ]}
        out = tmp_path / "summary.md"
        agg.write_markdown(out, [], None, retrieval, None, None, top_n=5)
        text = out.read_text()
        assert "s/record" in text
        assert "0.00415" in text      # the naive rate, not "0.0"
        assert "| 241 |" in text      # seconds per record for the baseline
        assert "150.9" in text        # the indexed rate is unchanged

    def test_csv_is_tidy_and_includes_every_section(self, tmp_path):
        rules = [{"rule": "r", "jobs": 1, "wall_seconds_sum": 1.0,
                  "wall_seconds_max": 1.0, "max_rss_gib": 0.1,
                  "cpu_seconds_sum": 1.0, "io_in_mib": 0.0, "io_out_mib": 0.0}]
        sampler_summary = {"peak_concurrent_rss_gib": 2.0}
        retrieval = {"measurements": [
            {"scenario": "pbi_indexed", "records": 10, "records_per_second": 5.0,
             "megabytes_per_second": 1.0, "wall_seconds": 2.0, "peak_rss_gib": 0.2},
            {"scenario": "api", "error": "ConnectionError: refused"},
        ]}
        disk = {"paths": {"/data/processed": {"exists": True, "apparent_gib": 3.0,
                                             "files": 7}},
                "total": {"apparent_gib": 3.0, "files": 7}}
        out = tmp_path / "summary.csv"
        agg.write_csv(out, rules, sampler_summary, retrieval, disk)

        import csv as _csv
        rows = list(_csv.DictReader(out.open()))
        assert {r["section"] for r in rows} == {"rule", "run", "disk", "retrieval"}
        errors = [r for r in rows if r["metric"] == "error"]
        assert len(errors) == 1 and "ConnectionError" in errors[0]["value"]


# ------------------------------------------------------------------- sampler

class TestSampleResources:
    def test_sample_once_emits_every_column(self):
        row, carry = sampler.sample_once(os.getpid(), started=0.0, prev_cpu=None,
                                         with_cgroup=False)
        assert set(row) == set(sampler.COLUMNS)
        assert int(row["n_processes"]) >= 1
        assert int(row["rss_bytes"]) > 0
        assert row["cpu_percent"] == ""  # no previous sample to difference against
        row2, _ = sampler.sample_once(os.getpid(), started=0.0, prev_cpu=carry,
                                      with_cgroup=False)
        assert row2["cpu_percent"] != ""

    def test_descendants_includes_self_and_children(self):
        tree = sampler._descendants(os.getpid())
        assert os.getpid() in tree

    def test_container_columns_are_blank_without_the_flag(self):
        row, _ = sampler.sample_once(os.getpid(), started=0.0, prev_cpu=None,
                                     with_cgroup=False)
        assert row["container_memory_working_set_bytes"] == ""

    def test_watcher_reports_blanks_when_no_container_matches(self):
        watcher = sampler.ContainerWatcher("no-such-container-xyz")
        got = watcher.sample(now=1000.0)
        assert set(got) == {c for c in sampler.COLUMNS if c.startswith("container_")}
        assert all(v == "" for v in got.values())
        assert watcher.running is False

    def test_watcher_reads_a_fake_cgroup(self, tmp_path, monkeypatch):
        """The three memory figures come from memory.current, memory.peak and
        memory.stat's anon / inactive_file."""
        cg = tmp_path / "docker-abc.scope"
        cg.mkdir()
        (cg / "memory.current").write_text("113482100736\n")
        (cg / "memory.peak").write_text("113489059840\n")
        (cg / "memory.stat").write_text(
            "anon 385036288\ninactive_file 97213259776\nfile 99000000000\n")
        (cg / "cpu.stat").write_text("usage_usec 1000000000\n")

        watcher = sampler.ContainerWatcher("whatever")
        monkeypatch.setattr(watcher, "_docker",
                            lambda *a: "abcdef123456" if a[0] == "ps" else "abc")
        monkeypatch.setattr(sampler.ContainerWatcher, "CGROUP_ROOTS",
                            (str(tmp_path / "docker-{id}.scope"),))

        got = watcher.sample(now=100.0)
        assert got["container_memory_anon_bytes"] == 385036288
        assert got["container_memory_current_bytes"] == 113482100736
        assert got["container_memory_peak_bytes"] == 113489059840
        # working set = current - inactive_file
        assert got["container_memory_working_set_bytes"] == 113482100736 - 97213259776
        assert got["container_cpu_percent"] == ""  # no previous sample yet

        (cg / "cpu.stat").write_text("usage_usec 1010000000\n")
        got2 = watcher.sample(now=110.0)
        # 10 CPU-seconds over 10 wall seconds = 100%
        assert got2["container_cpu_percent"] == "100.0"

    def test_rejects_a_dead_pid(self, tmp_path, capsys):
        # PID 2^22 is above the default pid_max and so cannot be running
        rc = sampler.main(["--output", str(tmp_path / "s.tsv"), "--pid", "4194304"])
        assert rc == 2
        assert "not running" in capsys.readouterr().err

    def test_writes_header_and_stops_at_max_duration(self, tmp_path):
        out = tmp_path / "s.tsv"
        rc = sampler.main(["--output", str(out), "--pid", str(os.getpid()),
                           "--interval", "0.1", "--max-duration", "0.35",
                           "--no-cgroup"])
        assert rc == 0
        lines = out.read_text().splitlines()
        assert lines[0].split("\t") == sampler.COLUMNS
        assert len(lines) >= 2


# ---------------------------------------------------------------------- disk

class TestDiskFootprint:
    def test_counts_files_and_sums_sizes(self, tmp_path):
        (tmp_path / "a").write_bytes(b"x" * 1000)
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "b").write_bytes(b"y" * 2000)

        got = footprint.measure_tree(tmp_path)
        assert got["files"] == 2
        assert got["apparent_bytes"] == 3000

    def test_hard_links_counted_once(self, tmp_path):
        target = tmp_path / "a"
        target.write_bytes(b"x" * 1000)
        os.link(target, tmp_path / "b")

        got = footprint.measure_tree(tmp_path)
        assert got["files"] == 1
        assert got["apparent_bytes"] == 1000

    def test_symlinks_are_not_followed(self, tmp_path):
        outside = tmp_path / "outside"
        outside.mkdir()
        (outside / "big").write_bytes(b"x" * 5000)
        root = tmp_path / "root"
        root.mkdir()
        os.symlink(outside, root / "link")

        got = footprint.measure_tree(root)
        assert got["apparent_bytes"] == 0

    def test_report_marks_absent_paths_and_totals_the_rest(self, tmp_path):
        (tmp_path / "f").write_bytes(b"z" * 10)
        report = footprint.measure([str(tmp_path), str(tmp_path / "nope")])
        assert report["paths"][str(tmp_path / "nope")] == {"exists": False}
        assert report["paths"][str(tmp_path)]["files"] == 1
        assert report["total"]["files"] == 1

    def test_subdirectory_breakdown(self, tmp_path):
        (tmp_path / "one").mkdir()
        (tmp_path / "one" / "f").write_bytes(b"a" * 100)
        (tmp_path / "two").mkdir()
        report = footprint.measure([str(tmp_path)], breakdown_depth=1)
        subs = report["paths"][str(tmp_path)]["subdirectories"]
        assert set(subs) == {"one", "two"}
        assert subs["one"]["apparent_bytes"] == 100

    def test_cli_writes_json(self, tmp_path):
        (tmp_path / "f").write_bytes(b"q" * 10)
        out = tmp_path / "fp.json"
        assert footprint.main(["--output", str(out), "--path", str(tmp_path)]) == 0
        assert json.loads(out.read_text())["total"]["files"] == 1


# --------------------------------------------------------------- environment

class TestDescribeEnvironment:
    def test_describes_cpu_memory_storage_software(self, tmp_path):
        record = describe.describe(tmp_path, label="test")
        assert record["label"] == "test"
        assert record["cpu"]["logical_cores"] >= 1
        assert record["memory"]["total_bytes"] > 0
        assert record["storage"]["exists"] is True
        assert record["software"]["python"]

    def test_no_identifying_information(self):
        """The record is published with the manuscript — it must not leak the
        machine's hostname or the user's name.

        Measured against a neutral path, since ``storage.path`` deliberately
        echoes the directory it was asked about.
        """
        record = describe.describe(Path("/"), label="test")
        blob = json.dumps(record).lower()
        import getpass
        import socket
        for secret in (socket.gethostname().lower(), getpass.getuser().lower()):
            if len(secret) > 3:  # a 3-char user name would match too much
                assert secret not in blob

    def test_cli_writes_json(self, tmp_path):
        out = tmp_path / "env.json"
        assert describe.main(["--output", str(out), "--data-path", str(tmp_path),
                              "--label", "container"]) == 0
        assert json.loads(out.read_text())["label"] == "container"

    def test_unreadable_data_path_is_reported_not_raised(self, tmp_path):
        """Python 3.13's Path.exists() raises PermissionError when a parent is
        not traversable — a Docker volume mountpoint seen as a normal user.
        A missing hardware detail must not abort a measured run."""
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            pytest.skip("root ignores directory permissions, so the path cannot be made unreadable")
        blocked = tmp_path / "blocked"
        blocked.mkdir()
        target = blocked / "data"
        target.mkdir()
        os.chmod(blocked, 0o000)
        try:
            record = describe.describe(target, label="docker-host")
            assert "error" in record["storage"]
            # the rest of the description still arrived
            assert record["cpu"]["logical_cores"] >= 1
            assert record["memory"]["total_bytes"] > 0

            out = tmp_path / "env.json"
            assert describe.main(["--output", str(out),
                                  "--data-path", str(target)]) == 0
        finally:
            os.chmod(blocked, 0o700)

    def test_a_failing_section_does_not_lose_the_others(self, tmp_path, monkeypatch):
        monkeypatch.setattr(describe, "_cpu_info",
                            lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        record = describe.describe(tmp_path, label="test")
        assert "boom" in record["cpu"]["error"]
        assert record["memory"]["total_bytes"] > 0


# ------------------------------------------------------- rule-level contract

# Aggregator rules and cleanup shells do no work worth measuring.
UNBENCHMARKED = {
    "all", "all_hosts", "all_sequences", "all_blast_dbs", "all_host_provenance",
    "download_all_tsvs", "download_all_gff3",
    "cleanup_extracted_phage_fasta", "cleanup_extracted_protein_fasta",
}

# Snakemake refuses `benchmark:` together with `cache: True` (a cache hit has no
# measurements to write), so these three keep the cache and are timed through
# `snakemake --stats` instead. Keeping the list here means the day someone drops
# the caching, the contract test asks for a benchmark directive again.
CACHED_RULES = {"download_protein_fasta", "download_phage_fasta", "download_gff3"}


def _rule_blocks(path: Path) -> dict[str, str]:
    text = path.read_text()
    blocks: dict[str, str] = {}
    matches = list(re.finditer(r"^rule\s+([A-Za-z_][A-Za-z0-9_]*)\s*:", text, re.M))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        blocks[m.group(1)] = text[m.start():end]
    return blocks


class TestRuleInstrumentation:
    def test_every_substantive_rule_is_benchmarked(self):
        missing = []
        for smk in sorted(RULES_DIR.glob("*.smk")):
            for name, block in _rule_blocks(smk).items():
                if name in UNBENCHMARKED:
                    continue
                cached = re.search(r"^\s+cache\s*:\s*True", block, re.M)
                has_bench = re.search(r"^\s+benchmark\s*:", block, re.M)
                if cached:
                    # Snakemake rejects the combination outright, so assert the
                    # pairing is as intended rather than demanding a directive.
                    assert name in CACHED_RULES, (
                        f"{smk.name}:{name} is newly cached; add it to CACHED_RULES")
                    assert not has_bench, (
                        f"{smk.name}:{name} combines cache: True with benchmark:, "
                        f"which Snakemake refuses")
                    continue
                if name in CACHED_RULES:
                    # caching was dropped: the rule can and should be benchmarked
                    assert has_bench, (
                        f"{smk.name}:{name} is no longer cached — give it a "
                        f"benchmark directive and remove it from CACHED_RULES")
                if not has_bench:
                    missing.append(f"{smk.name}:{name}")
        assert not missing, f"rules without a benchmark directive: {missing}"

    def test_benchmark_paths_are_unique(self):
        paths: dict[str, str] = {}
        for smk in sorted(RULES_DIR.glob("*.smk")):
            for name, block in _rule_blocks(smk).items():
                for stem in re.findall(r'bench\("([^"]+)"\)', block):
                    assert stem not in paths, (
                        f"{smk.name}:{name} reuses the benchmark path of {paths[stem]}")
                    paths[stem] = f"{smk.name}:{name}"
        assert paths, "no bench() calls found"

    def test_wildcard_rules_keep_their_wildcards_in_the_path(self):
        """A per-job rule must not write every job to one file."""
        for smk in sorted(RULES_DIR.glob("*.smk")):
            for name, block in _rule_blocks(smk).items():
                stems = re.findall(r'bench\("([^"]+)"\)', block)
                if not stems:
                    continue
                # wildcards used anywhere in the rule's output: block
                output_part = ""
                if "output:" in block:
                    tail = block.split("output:", 1)[1]
                    for line in tail.splitlines():
                        if re.match(r"\s{0,4}\w+\s*:", line) and not line.startswith("        "):
                            break  # next directive
                        output_part += line + "\n"
                wildcards = set(re.findall(r"\{(\w+)\}", output_part))
                wildcards -= {"output", "input", "params", "wildcards", "config"}
                if wildcards:
                    stem_wildcards = set(re.findall(r"\{(\w+)\}", stems[0]))
                    assert stem_wildcards, (
                        f"{smk.name}:{name} has wildcards {sorted(wildcards)} but a "
                        f"fixed benchmark path '{stems[0]}'")

    def test_helper_module_is_included_before_the_rules_that_use_it(self):
        for snakefile in ("Snakefile", "Snakefile.ci"):
            text = (REPO_ROOT / "workflow" / snakefile).read_text()
            bench_include = text.index('include: "rules/benchmarking.smk"')
            first_rule_include = min(
                text.index(f'include: "rules/{mod}.smk"')
                for mod in ("phagescope", "database", "sequences", "hosts")
                if f'include: "rules/{mod}.smk"' in text)
            assert bench_include < first_rule_include, (
                f"{snakefile} includes rule modules before benchmarking.smk")


class TestBenchHelper:
    def test_bench_keeps_wildcards_and_creates_the_static_prefix(self, tmp_path,
                                                                 monkeypatch):
        """bench() must not expand wildcards itself; Snakemake does that."""
        ns: dict = {}
        source = (RULES_DIR / "benchmarking.smk").read_text()
        # the module reads `config` and BASE_LOGS_DIR from the Snakefile scope
        ns["config"] = {"benchmarking": {"benchmark_dir": str(tmp_path / "bm")}}
        ns["BASE_LOGS_DIR"] = str(tmp_path)
        exec(compile(source, "benchmarking.smk", "exec"), ns)

        path = ns["bench"]("download_tsv/{feature}/{source}")
        assert path.endswith("download_tsv/{feature}/{source}.tsv")
        assert "{feature}" in path
        assert (tmp_path / "bm").is_dir()

        flat = ns["bench"]("create_duckdb")
        assert flat == str(tmp_path / "bm" / "create_duckdb.tsv")


class TestUsageMemory:
    """`measure_usage_memory.py` — the cost of reading a build, not making one."""

    def _fasta(self, tmp_path):
        path = tmp_path / "tiny.fasta"
        path.write_text(">p1 SourceA\nACGTACGTAC\n>p2 SourceB\nTTTTGGGGCC\n")
        return path

    def test_fasta_stage_reports_record_count_and_peak(self, tmp_path):
        row = usage.measure_fasta_index("phage_index", str(self._fasta(tmp_path)))
        assert row["stage"] == "phage_index"
        assert row["indexed_records"] == 2
        # it must actually read a record, not just open the file
        assert row["sample_bases_read"] == 10
        assert row["peak_gib"] > 0

    def test_database_stage_counts_records_and_reads_associations(self, tmp_path):
        duckdb = pytest.importorskip("duckdb")
        db = tmp_path / "tiny.duckdb"
        con = duckdb.connect(str(db))
        con.execute("CREATE TABLE fact_phages AS SELECT 'p1' AS Phage_ID")
        con.execute("CREATE VIEW phage_host_associations AS "
                    "SELECT 'p1' AS Phage_ID, 'RefSeq' AS Source_DB")
        con.close()

        row = usage.measure_database(str(db), rows=10)
        assert row["phage_records"] == 1
        assert row["association_rows_read"] == 1
        assert row["peak_gib"] > 0

    def test_report_is_cumulative_and_keeps_stage_order(self, tmp_path):
        out = tmp_path / "usage.json"
        fasta = self._fasta(tmp_path)
        assert usage.main([
            "--output", str(out),
            "--db", str(tmp_path / "absent.duckdb"),
            "--phage-fasta", str(fasta),
            "--protein-fasta", str(fasta),
        ]) == 0

        report = json.loads(out.read_text())
        # the figures only make sense as totals, so the report must say so
        assert report["cumulative"] is True
        assert [m["stage"] for m in report["measurements"]] == list(usage.STAGES)

    def test_a_missing_file_does_not_lose_the_other_stages(self, tmp_path):
        out = tmp_path / "usage.json"
        assert usage.main([
            "--output", str(out),
            "--db", str(tmp_path / "absent.duckdb"),
            "--phage-fasta", str(self._fasta(tmp_path)),
            "--protein-fasta", str(tmp_path / "absent.fasta"),
        ]) == 0

        rows = {m["stage"]: m for m in json.loads(out.read_text())["measurements"]}
        assert "error" in rows["database"]
        assert "error" in rows["protein_index"]
        assert rows["phage_index"]["indexed_records"] == 2

    def test_stage_selection_runs_in_declared_order_not_argument_order(self, tmp_path):
        out = tmp_path / "usage.json"
        fasta = self._fasta(tmp_path)
        assert usage.main([
            "--output", str(out),
            "--stage", "protein_index", "--stage", "phage_index",
            "--phage-fasta", str(fasta), "--protein-fasta", str(fasta),
        ]) == 0

        report = json.loads(out.read_text())
        assert [m["stage"] for m in report["measurements"]] == [
            "phage_index", "protein_index"]

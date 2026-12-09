# ----------------------------------------
# BENCHMARKING HELPERS (R1.2 / R2.3)
#
# Snakemake's `benchmark:` directive records, per job, wall-clock seconds,
# peak RSS/VMS, I/O counters and CPU time into a TSV. This module provides the
# path helper used by those directives so every rule writes under one directory
# with a predictable name.
#
# Measuring is free: the TSVs are a few hundred bytes per job and are written
# on every run, so a build whose timings are wanted needs no special invocation.
# The whole-run picture (peak *concurrent* memory, CPU utilisation over time,
# disk footprint, hardware description) cannot be derived from per-job peaks
# and is collected separately by scripts/run_pipeline_benchmark.sh.
#
# See docs/developer/benchmarking.md.
# ----------------------------------------

import os


def _benchmarking_config() -> dict:
    return config.get("benchmarking", {}) or {}


BENCHMARK_DIR = _benchmarking_config().get(
    "benchmark_dir", os.path.join(BASE_LOGS_DIR, "benchmarks")
)


def bench(name: str) -> str:
    """Return the benchmark TSV path for a rule, creating the directory lazily.

    ``name`` is the rule name, optionally with wildcard placeholders so that
    each job of a wildcard rule gets its own file::

        benchmark: bench("download_tsv/{feature}/{source}")

    Snakemake expands the wildcards, so the returned string must keep them
    verbatim — do not format them here.
    """
    path = os.path.join(BENCHMARK_DIR, f"{name}.tsv")
    # Only the static prefix can be created ahead of expansion; Snakemake
    # creates the remaining directories for the benchmark file itself.
    static_prefix = path.split("{", 1)[0]
    os.makedirs(os.path.dirname(static_prefix) or ".", exist_ok=True)
    return path

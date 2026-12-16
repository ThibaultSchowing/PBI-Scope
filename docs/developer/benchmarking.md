# Benchmarking

How to measure what a PBI-Scope build costs: wall-clock time per stage, peak
memory, disk footprint, and sequence-retrieval throughput. The numbers reported
in the application note are produced by exactly the commands below, so they can
be reproduced on other hardware.

## What is measured where

| Artefact | Produced by | Answers |
|---|---|---|
| `benchmarks/<rule>[/<wildcards>].tsv` | Snakemake's `benchmark:` directive, on every run | per-job wall time, peak RSS/VMS, I/O, CPU time |
| `benchmarks/runs/<id>/snakemake.log` | the captured Snakemake output | per-job timings for the cached download rules, which cannot carry a `benchmark:` directive |
| `benchmarks/runs/<id>/run_resource_samples.tsv` | `sample_resources.py` | **peak concurrent** memory and CPU over the whole run, read from the container's cgroup |
| `benchmarks/runs/<id>/host_description.json`, `container_description.json` | `describe_environment.py` | CPU model, cores, RAM, storage type, tool versions |
| `benchmarks/runs/<id>/disk_footprint.json` | `measure_disk_footprint.py` | final size, per directory and per file count |
| `benchmarks/runs/<id>/retrieval_throughput.json` | `benchmark_retrieval.py` | records/s and MB/s for each access path |
| `benchmarks/runs/<id>/usage_memory.json` | `measure_usage_memory.py` | memory needed to *read* a finished build, not to make one |
| `benchmarks/runs/<id>/benchmark_summary.{csv,md}` | `aggregate_benchmarks.py` | one table combining all of the above |

!!! warning "Measure the container, not the client"
    The pipeline runs inside a container, so the `docker compose run` process
    on the host is only the CLI — its process tree peaks at a few tens of MB
    and contains none of the work. `sample_resources.py` must therefore be
    given `--container pbi-scope-pipeline-run`, which reads the container's own
    cgroup v2 files from the host. The driver passes it; if you invoke the
    sampler by hand, don't omit it, or the memory figure will be the Docker
    client's.

!!! important "Three RAM figures, and which one to quote"
    The sampler records all three because they differ by orders of magnitude
    and answer different questions. Measured on a real build of this project:

    | Figure | Source | Example | Means |
    |---|---|---|---|
    | Anonymous pages | `memory.stat` `anon` | 0.4 GiB | what the processes actually allocated |
    | **Working set** | `memory.current` − `inactive_file` | **16.6 GiB** | the machine's RAM requirement — what `docker stats` shows |
    | Charged | `memory.peak` | 106 GiB | includes cached copies of the hundreds of GB written to disk |

    **Quote the working set.** The charged figure approaches the machine's RAM
    on any large build without the pipeline ever needing that much — it is only
    what the kernel's OOM killer acts on. Quoting it would overstate the
    requirement by nearly an order of magnitude; quoting anonymous pages alone
    would understate what the host must have free.

!!! important "Per-job peaks are not the machine's RAM requirement"
    A rule's `max_rss` is what one job used. With `--cores N` several jobs run
    at once, so the RAM a machine actually needs is the peak of the *sum* —
    which only the sampler measures. Likewise, summing a rule's wall times
    gives the *work* it represents, not the elapsed time it occupied. The
    summary report states both and labels them.

## Running a measured build

```bash
# Validate the harness first — minutes, not hours (2 sources)
scripts/run_pipeline_benchmark.sh --ci --cores 4

# Check the wiring without running anything
scripts/run_pipeline_benchmark.sh --dry-run

# Full measured build: 12-18 hours, downloads from NCBI and PhageScope.
# Run it inside tmux/screen.
scripts/run_pipeline_benchmark.sh --cores 8
```

Each invocation writes to `pipeline_logs/benchmarks/runs/<timestamp>/` and
snapshots the per-rule TSVs into it, so a later run cannot overwrite numbers a
manuscript cites.

Retrieval throughput needs a finished database, so it is a separate step. Two
details about the analysis container matter: it mounts `/pipeline-logs`
**read-only**, so results must be written to `/results` (the host's `./outputs`)
and copied afterwards, and its working directory is not the repository root, so
mount the scripts in rather than referring to a path inside the image.

```bash
# the two fast scenarios (seconds per repeat)
docker compose run --rm -v "$PWD/workflow/scripts/benchmarking:/bench:ro" \
    --entrypoint python3 analysis /bench/benchmark_retrieval.py \
    --output /results/retrieval_throughput.json \
    --host-mapping /data/processed/sequences/host_fasta_mapping.json \
    --records 2000 --repeats 2 --scenario pbi_indexed --scenario pbi_streaming
cp outputs/retrieval_throughput.json pipeline_logs/benchmarks/runs/<id>/

# the unindexed baseline: ~4 minutes PER RECORD on a real build, so run it
# separately and merge the two JSONs' "measurements" lists before aggregating
docker compose run --rm -v "$PWD/workflow/scripts/benchmarking:/bench:ro" \
    --entrypoint python3 analysis /bench/benchmark_retrieval.py \
    --output /results/retrieval_naive.json \
    --scenario naive_scan --naive-records 1

# fold it into the summary without re-running the pipeline
scripts/run_pipeline_benchmark.sh --skip-pipeline
```

`--host-mapping` is needed for the streaming scenario: host sequences live in
per-host FASTA files indexed by `host_fasta_mapping.json`, not in one merged
file. Without it the dataset yields phage sequences only and the byte rate is
understated by two orders of magnitude.

### Retrieval scenarios

| Scenario | Path exercised |
|---|---|
| `pbi_indexed` | `SequenceRetriever.get_phage_genome` — random access via the pyfaidx index |
| `pbi_streaming` | `PhageHostStreamingDataset` iterated in batches, as a PyTorch `DataLoader` does |
| `api` | the same access over HTTP via `APIClient` (needs the API running) |
| `naive_scan` | the baseline without an index: one full FASTA scan per record |

`naive_scan` is deliberately run on a much smaller sample (`--naive-records`,
default 3) because it is four orders of magnitude slower: each record costs one
pass over the ~50 GiB merged FASTA, about 4 minutes. The default was 25 until a
measured run showed that meant 2.5 TB of reads. The per-record figure is the
comparable one, and both it and the sample size are reported alongside the rate
— `records_per_second` rounds to `0.0` at this speed, so read
`seconds_per_record`, which the summary table also prints. Record sampling is
seeded (`--seed`, default 42), so repeated runs draw the same records.

Pass `--host-evidence source_provided_unspecified` to measure the streaming
path with computationally predicted hosts excluded (see
[Host Resolution](../database/host-resolution.md#host-evidence-provenance)).

#### Measured on the December 2026 build

| Scenario | Rate |
|---|---|
| `pbi_indexed` | 145 records/s (5.6 MB/s) |
| `pbi_streaming` | 51 samples/s (182 MB/s) |
| `naive_scan` | 241 s **per record** |

Hardware: Intel Xeon E5-2650 at 2.00 GHz, 16 physical / 32 logical cores, 377.8 GiB of RAM, ext4
on a **rotating disk**. These are therefore a floor; an SSD- or NVMe-backed machine will do better.
The three-order-of-magnitude gap between the indexed path and `naive_scan` is what the index buys.

## What it costs to *use* a build

Everything above measures the build. Users who install a release instead need a
different number, and quoting the build's peak RAM at them overstates the
requirement by two orders of magnitude. `measure_usage_memory.py` measures three
**cumulative** stages against a finished product, read-only:

```bash
docker compose run --rm -v "$PWD/workflow/scripts/benchmarking:/bench:ro" \
    --entrypoint python3 analysis /bench/measure_usage_memory.py \
    --output /results/usage_memory.json
cp outputs/usage_memory.json pipeline_logs/benchmarks/runs/<id>/
```

| Stage | What is open | Peak RAM on the December 2026 build |
|---|---|---|
| `database` | DuckDB only: a count and a page of `phage_host_associations` | 0.7 GiB, under 2 s |
| `phage_index` | and the merged phage FASTA's lookup table | 1.4 GiB, one-off 69 s for 1,327,915 entries |
| `protein_index` | and the merged protein FASTA's lookup table | 42.8 GiB, 17 min for 70,523,353 entries |

The protein lookup table is the outlier and the reason the stages are reported
separately: metadata work and phage-sequence retrieval fit on a laptop, while
bulk protein access wants a machine of the same class as the build machine — or
the REST API, where one server holds the table open and many clients share it.

Peak RAM use is this process's own high-water mark, which never decreases, so
the figures are totals and only make sense in this order. Running `--stage
protein_index` alone gives the protein stage's own cost, which is lower than the
total but not what a user experiences, since the database is open too.

## Adding a benchmark to a new rule

```python
rule my_new_rule:
    input: ...
    output: ...
    benchmark:
        bench("my_new_rule")          # one job
        # bench("my_new_rule/{source}")  # one file per job, for a wildcard rule
    script: ...
```

Three constraints, all enforced by `tests/test_benchmarking.py`:

1. **`benchmark:` must come before `script:`/`shell:`/`run:`.** Snakemake
   rejects any directive after the execution block.
2. **A wildcard rule must keep its wildcards in the benchmark path**, or every
   job writes to the same file and Snakemake refuses to build the DAG.
3. **`benchmark:` cannot be combined with `cache: True`.** A cache hit has no
   measurements to record, so `download_phage_fasta`,
   `download_protein_fasta` and `download_gff3` keep their caching, and their
   wall times are recovered by parsing the captured Snakemake log (one-second
   resolution, no memory figures). The test fails if that pairing changes in
   either direction.

The helper lives in `workflow/rules/benchmarking.smk` and must be `include:`d
before any rule module that calls `bench()` — in both `Snakefile` and
`Snakefile.ci`.

## Configuration

```yaml
benchmarking:
  benchmark_dir: "/pipeline-logs/benchmarks"
  sample_interval_seconds: 5.0
  footprint_paths: ["/data/processed", "/data/intermediate", "/data/raw"]
```

Benchmark TSVs are written on every run and cost nothing measurable; only the
sampler, footprint, description and aggregation steps are specific to the
driver script.

## Retaining run evidence

Measuring a run is worthless if the next run erases the measurement. Snakemake
deletes a rule's outputs before re-running that rule, and several files under
`pipeline_logs/` are rule outputs — `csv/host_metadata.csv`,
`csv/assembly_metadata.csv`, `csv/phage_host_links.csv`, the host status report,
the validation reports. A partial rebuild therefore destroys the previous run's
evidence before writing the new one, and some of those files need a full ~17 h
run to regenerate. `protected()` is not the answer: it makes Snakemake refuse to
re-run the rule, blocking the rebuild instead of preserving its predecessor.

`workflow/rules/retention.smk` registers an `onstart` handler that copies
`pipeline_logs/` to a timestamped directory before the first job runs, then
prunes to the last *N* copies. `onstart` does not fire under `--dry-run`, so a
dry run copies nothing.

```yaml
log_retention:
  enabled: true
  directory: "/pipeline-logs/retained"
  keep: 5
```

| Override | Effect |
|---|---|
| `PBI_LOGS_RETENTION=off` | skip retention entirely |
| `PBI_LOGS_RETENTION_DIR` | write the copies elsewhere |
| `PBI_LOGS_RETENTION_KEEP` | how many copies to keep |

Each copy carries a `RETENTION.json` recording when it was taken, from where,
and how many files and bytes it holds; the run log prints the destination and
every pruned copy. `__pycache__` and the retention root itself are skipped, so a
copy never contains its predecessors.

A full `pipeline_logs/` is roughly 1 GB, so five copies cost about 5 GB — next
to nothing beside the 278 GB a build keeps. The default root is **inside**
`pipeline_logs/`, hence on the same filesystem as the originals: that guards
against Snakemake deleting a file, not against losing the disk. Point
`PBI_LOGS_RETENTION_DIR` at another mount if the second matters.

The helper also runs by hand, which is the way to take a copy before something
other than Snakemake touches the directory:

```bash
python workflow/scripts/retention/retain_logs.py pipeline_logs --keep 5
```

## Snakemake version notes

Measured against **Snakemake 9.27** (the version in the pipeline image):

- `--stats`, which earlier versions used for per-job timings, **no longer
  exists**. The driver passes `--benchmark-extended` instead, which adds
  `jobid`, `rule_name`, `wildcards`, `threads`, `cpu_usage` and `input_size_mb`
  columns to each benchmark TSV. The aggregator reads columns by name and
  tolerates their absence, so older TSVs still parse.
- Job timings in the log appear as a timestamp line, a `rule`/`localrule`
  block carrying `jobid: N`, and later `Finished jobid: N (Rule: name)`. The
  parser accepts the older `Finished job N.` form too, and counts jobs whose
  completion line never arrives as `unfinished` rather than inventing a
  duration.

## Privacy

`describe_environment.py` records hardware and tool versions only — never the
hostname, user name or paths other than the one it was asked about — so the
output can be published alongside a manuscript. A test asserts this.

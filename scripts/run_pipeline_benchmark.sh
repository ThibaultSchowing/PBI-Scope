#!/usr/bin/env bash
#
# Run the PBI-Scope pipeline under measurement (R1.2 / R2.3).
#
# Captures, in one pass:
#   1. the machine description (CPU, RAM, storage) on the Docker host;
#   2. a whole-run resource sample series (peak concurrent memory, CPU);
#   3. Snakemake's per-job stats and per-rule benchmark TSVs;
#   4. the final disk footprint;
#   5. an aggregated CSV + Markdown summary for the manuscript supplement.
#
# Usage:
#   scripts/run_pipeline_benchmark.sh [--cores N] [--ci] [--dry-run]
#                                     [--skip-pipeline] [-- EXTRA SNAKEMAKE ARGS]
#
#   --cores N        cores passed to Snakemake (default 8)
#   --ci             use workflow/Snakefile.ci (2 sources, minutes not hours)
#   --dry-run        snakemake -n only; useful to check the wiring first
#   --skip-pipeline  measure nothing, only re-aggregate existing artefacts
#
# A FULL RUN TAKES 12-18 HOURS and downloads from NCBI and PhageScope. Run it
# deliberately, inside tmux/screen, and prefer --ci to validate the harness
# first. Retrieval throughput is NOT measured here: it needs a built database,
# so run it afterwards (the script prints the command).
#
set -euo pipefail

# Everything lives in main(), called on the last line. Bash reads a script
# incrementally as it executes, so editing this file during a 16-hour run makes
# it resume at a stale byte offset and die with a syntax error -- which is
# exactly what happened on 2026-12-02, losing the post-run measurements of an
# otherwise successful build. Defining a function forces bash to parse the whole
# body before any of it runs, so later edits cannot corrupt a run in flight.
main() {

CORES=8
SNAKEFILE="workflow/Snakefile"
DRY_RUN=0
SKIP_PIPELINE=0
EXTRA_ARGS=()

while [[ $# -gt 0 ]]; do
    case "$1" in
        --cores) CORES="$2"; shift 2 ;;
        --ci) SNAKEFILE="workflow/Snakefile.ci"; shift ;;
        --dry-run) DRY_RUN=1; shift ;;
        --skip-pipeline) SKIP_PIPELINE=1; shift ;;
        --) shift; EXTRA_ARGS=("$@"); break ;;
        -h|--help)
            # The usage block is the comment header of this file; print it
            # rather than maintaining a second copy that can drift.
            sed -n '2,/^set -euo/p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//; /^set -euo/d'
            return 0 ;;
        *) echo "Unknown argument: $1" >&2; return 2 ;;
    esac
done

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

BENCH_DIR="pipeline_logs/benchmarks"
RUN_ID="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_DIR="${BENCH_DIR}/runs/${RUN_ID}"
mkdir -p "$RUN_DIR"

echo "=== PBI-Scope benchmark run ${RUN_ID}"
echo "    snakefile: ${SNAKEFILE}, cores: ${CORES}, artefacts: ${RUN_DIR}"

# ---------------------------------------------------------------- 1. machine
# Described on the host, then from inside the container further down (the two
# differ in cgroup limits and in what they can see of the volume).
#
# The data volume's mountpoint is root-owned, so a normal user cannot stat it;
# ask about it only if it is readable, and otherwise describe the repository's
# own filesystem, which is what pipeline_logs/ is written to. The container-side
# record covers /data properly.
# Compose prefixes volume names with the project ("pbi-scope_pbi-data"), and a
# stale unprefixed "pbi-data" may also exist — inspecting that one describes the
# wrong device, so resolve the real name through compose.
VOLUME_NAME="$(docker compose config --format json 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"]["pbi-data"]["name"])' \
    2>/dev/null || echo pbi-data)"
VOLUME_PATH="$(docker volume inspect "$VOLUME_NAME" --format '{{ .Mountpoint }}' 2>/dev/null || true)"
if [[ -z "$VOLUME_PATH" || ! -r "$VOLUME_PATH" ]]; then
    VOLUME_PATH="$REPO_ROOT"
fi
python3 workflow/scripts/benchmarking/describe_environment.py \
    --output "${RUN_DIR}/host_description.json" \
    --data-path "$VOLUME_PATH" \
    --label docker-host || echo "WARNING: host description failed, continuing"

if [[ "$SKIP_PIPELINE" -eq 0 ]]; then
    # --stats was removed in Snakemake 8; per-job timings come from the
    # benchmark TSVs, and from the captured log for the rules that cannot carry
    # a benchmark directive (see docs/developer/benchmarking.md).
    SNAKE_ARGS=(--cores "$CORES" --use-conda --snakefile "$(basename "$SNAKEFILE")"
                --benchmark-extended --rerun-incomplete)
    [[ "$DRY_RUN" -eq 1 ]] && SNAKE_ARGS+=(-n)
    [[ ${#EXTRA_ARGS[@]} -gt 0 ]] && SNAKE_ARGS+=("${EXTRA_ARGS[@]}")

    # ------------------------------------------------------------ 2. sampler
    # Started before the pipeline and told to watch it: when the compose run
    # exits, the sampler sees its PID disappear and flushes.
    # Process substitution, not a pipe: $! must be the compose process so the
    # sampler watches the pipeline rather than tee.
    SNAKE_LOG="${RUN_DIR}/snakemake.log"
    docker compose run --rm pipeline snakemake "${SNAKE_ARGS[@]}" \
        > >(tee "$SNAKE_LOG") 2>&1 &
    PIPELINE_PID=$!
    echo "    pipeline PID ${PIPELINE_PID}"

    # --container is essential: the pipeline runs inside a container, so
    # $PIPELINE_PID's process tree holds only the docker client (tens of MB).
    # The watcher reads the container's own cgroup from the host.
    python3 workflow/scripts/benchmarking/sample_resources.py \
        --output "${RUN_DIR}/run_resource_samples.tsv" \
        --interval "${SAMPLE_INTERVAL:-5}" \
        --pid "$PIPELINE_PID" \
        --container pbi-scope-pipeline-run \
        --stop-when-container-exits &
    SAMPLER_PID=$!

    set +e
    wait "$PIPELINE_PID"
    PIPELINE_STATUS=$?
    set -e
    kill "$SAMPLER_PID" 2>/dev/null || true
    wait "$SAMPLER_PID" 2>/dev/null || true
    echo "    pipeline exited with status ${PIPELINE_STATUS}"

    if [[ "$DRY_RUN" -eq 1 ]]; then
        echo "=== dry run complete; no measurements to aggregate"
        exit "$PIPELINE_STATUS"
    fi
else
    PIPELINE_STATUS=0
    echo "    --skip-pipeline: re-aggregating existing artefacts"
fi

# ----------------------------------------------------------- 3. disk, inside
# Measured in the container so the volume paths resolve as the pipeline sees them.
docker compose run --rm --entrypoint python3 pipeline \
    scripts/benchmarking/measure_disk_footprint.py \
    --output "/pipeline-logs/benchmarks/runs/${RUN_ID}/disk_footprint.json" \
    --path /data/processed --path /data/intermediate --path /data/raw \
    || echo "WARNING: disk footprint failed, continuing"

docker compose run --rm --entrypoint python3 pipeline \
    scripts/benchmarking/describe_environment.py \
    --output "/pipeline-logs/benchmarks/runs/${RUN_ID}/container_description.json" \
    --data-path /data --label container \
    || echo "WARNING: container description failed, continuing"

# --------------------------------------------------------------- 4. collect
# Per-rule TSVs are written by the rules themselves into pipeline_logs/benchmarks/;
# snapshot them next to this run's artefacts so a later run does not overwrite
# the numbers a manuscript cites.
if compgen -G "${BENCH_DIR}/*" > /dev/null; then
    mkdir -p "${RUN_DIR}/rules"
    for entry in "${BENCH_DIR}"/*; do
        name="$(basename "$entry")"
        [[ "$name" == "runs" ]] && continue
        cp -r "$entry" "${RUN_DIR}/rules/" 2>/dev/null || true
    done
fi

# -------------------------------------------------------------- 5. aggregate
python3 workflow/scripts/benchmarking/aggregate_benchmarks.py \
    --benchmark-dir "${RUN_DIR}/rules" \
    --sampler "${RUN_DIR}/run_resource_samples.tsv" \
    --environment "${RUN_DIR}/container_description.json" \
    --footprint "${RUN_DIR}/disk_footprint.json" \
    --retrieval "${RUN_DIR}/retrieval_throughput.json" \
    --snakemake-log "${RUN_DIR}/snakemake.log" \
    --output-csv "${RUN_DIR}/benchmark_summary.csv" \
    --output-markdown "${RUN_DIR}/benchmark_summary.md"

echo
echo "=== Artefacts in ${RUN_DIR}"
ls -1 "${RUN_DIR}"
echo
echo "Retrieval throughput is measured separately, against the built database."
echo "The analysis image mounts /pipeline-logs read-only, so write to /results"
echo "(./outputs) and copy the file into the run directory afterwards:"
echo
echo "  docker compose run --rm -v \"\$PWD/workflow/scripts/benchmarking:/bench:ro\" \\"
echo "      --entrypoint python3 analysis /bench/benchmark_retrieval.py \\"
echo "      --output /results/retrieval_throughput.json \\"
echo "      --host-mapping /data/processed/sequences/host_fasta_mapping.json \\"
echo "      --records 2000 --repeats 2 --scenario pbi_indexed --scenario pbi_streaming"
echo "  cp outputs/retrieval_throughput.json ${RUN_DIR}/"
echo
echo "The unindexed baseline is a separate, much slower run -- one full pass over"
echo "the ~50 GiB merged FASTA per record, roughly 4 minutes each -- so give it its"
echo "own output file and merge the two JSONs before aggregating:"
echo
echo "  docker compose run --rm -v \"\$PWD/workflow/scripts/benchmarking:/bench:ro\" \\"
echo "      --entrypoint python3 analysis /bench/benchmark_retrieval.py \\"
echo "      --output /results/retrieval_naive.json \\"
echo "      --scenario naive_scan --naive-records 1"
echo
echo "then re-run this script with --skip-pipeline to fold it into the summary."

return "$PIPELINE_STATUS"
}

main "$@"

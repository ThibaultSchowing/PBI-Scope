#!/usr/bin/env bash
#
# Show the state of a measured pipeline run started by run_pipeline_benchmark.sh.
#
# Usage:
#   scripts/benchmark_status.sh              # latest run
#   scripts/benchmark_status.sh <run-id>     # a specific run, e.g. 20261202T133332Z
#   scripts/benchmark_status.sh -f           # follow the pipeline log (Ctrl-C to stop)
#
# Read-only: it inspects logs, the sampler TSV and the container. It never
# starts, stops or changes anything.
#
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

FOLLOW=0
RUN_ID=""
for arg in "$@"; do
    case "$arg" in
        -f|--follow) FOLLOW=1 ;;
        *) RUN_ID="$arg" ;;
    esac
done

RUNS_DIR="pipeline_logs/benchmarks/runs"
if [[ -z "$RUN_ID" ]]; then
    RUN_DIR="$(ls -1dt "$RUNS_DIR"/*/ 2>/dev/null | head -1)"
    [[ -z "$RUN_DIR" ]] && { echo "No runs under ${RUNS_DIR}/"; exit 1; }
    RUN_DIR="${RUN_DIR%/}"
else
    RUN_DIR="${RUNS_DIR}/${RUN_ID}"
    [[ -d "$RUN_DIR" ]] || { echo "No such run: $RUN_DIR"; exit 1; }
fi
SNAKE_LOG="${RUN_DIR}/snakemake.log"

if [[ "$FOLLOW" -eq 1 ]]; then
    echo "Following ${SNAKE_LOG} — Ctrl-C to stop (this does not affect the run)"
    exec tail -f "$SNAKE_LOG"
fi

echo "=== Run $(basename "$RUN_DIR")"

# ---------------------------------------------------------------- is it alive
CONTAINER="$(docker ps --filter name=pbi-scope-pipeline-run \
    --format '{{.Names}}\t{{.Status}}' 2>/dev/null | head -1)"
DRIVER_PIDS="$(pgrep -f 'run_pipeline_benchmark.sh' 2>/dev/null | tr '\n' ' ')"
if [[ -n "$CONTAINER" ]]; then
    printf 'container : %s\n' "$CONTAINER"
else
    printf 'container : not running\n'
fi
printf 'driver    : %s\n' "${DRIVER_PIDS:-not running}"

# ----------------------------------------------------------------- progress
if [[ -f "$SNAKE_LOG" ]]; then
    PROGRESS="$(grep -oE '[0-9]+ of [0-9]+ steps \([0-9]+%\) done' "$SNAKE_LOG" | tail -1)"
    printf 'progress  : %s\n' "${PROGRESS:-no step line yet}"
    RUNNING="$(grep -E '^(local)?rule ' "$SNAKE_LOG" | tail -3 | sed 's/:$//' \
        | sed 's/^/            /')"
    [[ -n "$RUNNING" ]] && printf 'last rules:\n%s\n' "$RUNNING"
    FAILED="$(grep -cE '^Error in rule|Exiting because' "$SNAKE_LOG" 2>/dev/null)"
    [[ "${FAILED:-0}" -gt 0 ]] && printf '⚠️  errors   : %s — see %s\n' "$FAILED" "$SNAKE_LOG"
fi

# ------------------------------------------------------------------ resources
SAMPLES="${RUN_DIR}/run_resource_samples.tsv"
if [[ -s "$SAMPLES" ]]; then
    python3 - "$SAMPLES" <<'PY'
import csv, sys
rows = [r for r in csv.DictReader(open(sys.argv[1]), delimiter="\t")]
if not rows:
    sys.exit()
def num(row, key):
    v = row.get(key, "")
    try:
        return float(v)
    except (TypeError, ValueError):
        return None
def gib(v):
    return None if v is None else v / 1024 ** 3
last = rows[-1]
elapsed = num(last, "elapsed_s") or 0.0
def peak(key):
    vals = [num(r, key) for r in rows]
    vals = [v for v in vals if v is not None]
    return max(vals) if vals else None
ws_now, ws_peak = gib(num(last, "container_memory_working_set_bytes")), gib(peak("container_memory_working_set_bytes"))
anon_now = gib(num(last, "container_memory_anon_bytes"))
charged_now = gib(num(last, "container_memory_current_bytes"))
cpu_now, cpu_peak = num(last, "container_cpu_percent"), peak("container_cpu_percent")
fmt = lambda v: "n/a" if v is None else f"{v:.1f}"
print(f"elapsed   : {elapsed/3600:.2f} h ({len(rows)} samples)")
if ws_now is None:
    print("memory    : no container samples — was the sampler given --container?")
else:
    print(f"memory    : working set {fmt(ws_now)} GiB now, {fmt(ws_peak)} GiB peak"
          f"  |  anon {fmt(anon_now)} GiB  |  charged {fmt(charged_now)} GiB incl. cache")
    print(f"cpu       : {fmt(cpu_now)}% now, {fmt(cpu_peak)}% peak  (100% = one core)")
PY
else
    echo "elapsed   : no sampler data yet"
fi

# ------------------------------------------------------------------ artefacts
TSV_COUNT="$(find pipeline_logs/benchmarks -name '*.tsv' -not -name 'run_resource*' \
    2>/dev/null | wc -l | tr -d ' ')"
printf 'benchmarks: %s per-job TSVs written\n' "$TSV_COUNT"

VOLUME_NAME="$(docker compose config --format json 2>/dev/null \
    | python3 -c 'import json,sys; print(json.load(sys.stdin)["volumes"]["pbi-data"]["name"])' \
    2>/dev/null || echo pbi-scope_pbi-data)"
SIZE="$(docker run --rm -v "${VOLUME_NAME}":/v:ro busybox du -sh /v 2>/dev/null \
    | awk '{print $1}')"
printf 'data vol  : %s (%s)\n' "${SIZE:-unknown}" "$VOLUME_NAME"

echo
echo "follow the pipeline : scripts/benchmark_status.sh -f"
echo "live container stats: docker stats \$(docker ps --filter name=pbi-scope-pipeline-run -q)"
echo "artefacts           : ${RUN_DIR}/"

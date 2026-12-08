#!/bin/bash
# Subtask 22, step 4 (docs/SECOND_RUNTIME.md, "Pre-registration"): the
# second runtime's runs, on one day, at the frozen tag.
#
#   STAGE=functional: the functional check, users 0 to 4 of the six
#       LangGraph cells (lg_shared_inhouse, lg_replicated_inhouse,
#       lg_native_inhouse at H = 0 and 2), then FC1 to FC11 against the
#       November pilot cells; the driver fails if any criterion fails.
#   STAGE=cells: the six LangGraph cells on pilot_v1's 30 users, then the
#       six AIOS reference cells (kernel_shared in-house, replicated_inhouse,
#       native_inhouse at H = 0 and 2) through scripts/run_pilot_v1_graphiti.sh
#       (BACKEND=inhouse, JUDGE=none, the same TAG), then the check that
#       every results file ran on the same Ollama server version and model
#       digests, then the analysis (benchmarks/shared_memory/second_runtime.py).
#
# No judge: the judge's window comes after (rejudge.py, through a kernel).
# No kernel may listen on port 8000 during a LangGraph cell (FC2), and the
# shared cells run the agents' process in macOS's sandbox (FC6): the
# driver stops if sandbox-exec is missing. Both repos must be at TAG
# (neurips-subtask-22-code) with no tracked change. RUN_PREFIX and OUTROOT
# (relative to the Cerebrum checkout) are required and new for every run;
# a resume keeps them: a finished cell is skipped. ARCHIVE, when set, is a
# new directory the OUTROOT is copied into through archive_artifacts.py.
# The LangGraph cells' settings are the kernel's memory block after the
# switches the AIOS cells run with (scripts/langgraph_settings.py).
# Run from the AIOS repo, detached:
#   OUT=results/s22_functional; mkdir -p ../Cerebrum/$OUT
#   STAGE=functional TAG=neurips-subtask-22-code RUN_PREFIX=s22f OUTROOT=$OUT nohup bash scripts/run_second_runtime.sh > ../Cerebrum/$OUT/driver.log 2>&1 &
set -u
AIOS="$(pwd)"
CEREBRUM="$AIOS/../Cerebrum"
"$AIOS/.venv/bin/python" "$AIOS/scripts/check_conflict_copies.py" || exit 1
# Passed to the harness as every driver does (Subtask 20b, G6); a
# LangGraph cell has no kernel: its sessions are the layer's.
KERNEL_SESSIONS="${KERNEL_SESSIONS:-on}"
STAGE="${STAGE:-functional}"
case "$STAGE" in
    functional) TRIALS="${TRIALS:-5}" ;;
    cells) TRIALS="${TRIALS:-30}" ;;
    *) echo "STAGE must be functional or cells" >&2; exit 1 ;;
esac
[ -n "${TAG:-}" ] || { echo "set TAG, the frozen code's tag" >&2; exit 1; }
[ -n "${RUN_PREFIX:-}" ] || {
    echo "set RUN_PREFIX, new for every run (known issue 36)" >&2; exit 1; }
[ -n "${OUTROOT:-}" ] || {
    echo "set OUTROOT, the run's own (a resume keeps it)" >&2; exit 1; }
[ -z "${ARCHIVE:-}" ] || [ ! -e "$ARCHIVE" ] || {
    echo "$ARCHIVE exists: set a new ARCHIVE" >&2; exit 1; }
DATASET="pilot_v1"
SCHEDULE="benchmarks/shared_memory/data/pilot_v1_schedule.json"
NOVEMBER="${NOVEMBER:-results/pilot_v1_hetero}"
METHODS="lg_shared_inhouse lg_replicated_inhouse lg_native_inhouse"
LEVELS="0 2"
LOGS="$CEREBRUM/$OUTROOT/logs"

clean() {  # $1 = repo: prints HEAD, or fails on tracked changes
    git -C "$1" diff --quiet HEAD || {
        echo "$1 has tracked changes" >&2; return 1; }
    git -C "$1" rev-parse HEAD
}
HARNESS_COMMIT=$(clean "$CEREBRUM") || exit 1
KERNEL_COMMIT=$(clean "$AIOS") || exit 1
for repo in "$CEREBRUM" "$AIOS"; do
    tagged=$(git -C "$repo" rev-parse "$TAG^{commit}" 2>/dev/null) || {
        echo "no $TAG tag in $repo" >&2; exit 1; }
    [ "$(git -C "$repo" rev-parse HEAD)" = "$tagged" ] || {
        echo "$repo is not at $TAG" >&2; exit 1; }
done
# SANDBOX_EXEC names the sandbox command (tests name a missing one).
command -v "${SANDBOX_EXEC:-sandbox-exec}" > /dev/null || {
    echo "sandbox-exec is not available: the shared cells stop" >&2; exit 1; }
no_kernel() {
    if lsof -nP -iTCP:8000 -sTCP:LISTEN > /dev/null 2>&1; then
        echo "port 8000 is in use: a LangGraph cell runs with no kernel" >&2
        exit 1
    fi
}
mkdir -p "$LOGS"
SETTINGS="$CEREBRUM/$OUTROOT/settings.json"
"$AIOS/.venv/bin/python" scripts/langgraph_settings.py --out "$SETTINGS" \
    --provider in-house --kernel-memory on --barrier-timeout-ms 60000 \
    || exit 1

cell_done() {
    python3 "$AIOS/scripts/pilot_cell_done.py" "$1" "$TRIALS" --strict \
        --commit "$HARNESS_COMMIT" --kernel-commit "$KERNEL_COMMIT"
}

run_cell() {  # $1 = method, $2 = level, $3 = tree (functional|cells)
    local method=$1 level=$2 tree=$3
    local cell="$OUTROOT/$tree/qwen/lg/h${level}_$method"
    local file="$CEREBRUM/$cell/results_$method.json"
    local name="${tree}_${method}_h$level"
    cell_done "$file" && { echo "$(date) skip $name"; return 0; }
    no_kernel
    # Each attempt at a cell its own store and run id (so its own users):
    # a cell run again after a failure never reads the failed attempt's
    # rows.
    local attempt; attempt=$(date +%Y%m%dT%H%M%S)-$$
    echo "$(date) start $name (attempt $attempt)"
    (unset LANGSMITH_TRACING LANGCHAIN_TRACING_V2
     export CEREBRUM_LANGGRAPH_SETTINGS="$SETTINGS"
     export CEREBRUM_LANGGRAPH_MEMORY_DIR="$CEREBRUM/.langgraph_memory/$RUN_PREFIX/$tree/h$level/$attempt"
     export CEREBRUM_LANGGRAPH_LOG_DIR="$LOGS"
     export CEREBRUM_LANGGRAPH_SANDBOX=on
     export AIOS_ROOT="$AIOS"
     cd "$CEREBRUM" && .venv/bin/python \
        -m benchmarks.shared_memory.run_evaluation \
        --kernel-sessions "$KERNEL_SESSIONS" \
        --dataset "$DATASET" --trials "$TRIALS" --method "$method" \
        --assistant-model "qwen2.5:7b:ollama" --no-judge \
        --heterogeneity "$level" --schedule "$SCHEDULE" \
        --run-id "$RUN_PREFIX-$tree-$method-h$level-$attempt" \
        --output "$cell" > "$LOGS/$name.log" 2>&1) || {
        echo "$(date) FAILED $name"; exit 1; }
    cell_done "$file" || { echo "$(date) INCOMPLETE $name"; exit 1; }
    echo "$(date) done $name"
}

analysis() {  # the second runtime's analysis module, from Cerebrum
    (cd "$CEREBRUM" && .venv/bin/python \
        -m benchmarks.shared_memory.second_runtime "$@")
}

if [ "$STAGE" = functional ]; then
    for level in $LEVELS; do
        for method in $METHODS; do
            run_cell "$method" "$level" functional
        done
    done
    analysis --functional --langgraph "$OUTROOT/functional" \
        --november "$NOVEMBER" --users "$TRIALS" \
        --markdown "$OUTROOT/functional_check.md" \
        --json "$OUTROOT/functional_check.json" || exit 1
    if grep -q "FAIL" "$CEREBRUM/$OUTROOT/functional_check.md"; then
        echo "$(date) FUNCTIONAL CHECK FAILED"; exit 1
    fi
    echo "$(date) FUNCTIONAL CHECK PASSED"
else
    for level in $LEVELS; do
        for method in $METHODS; do
            run_cell "$method" "$level" cells
        done
    done
    # The AIOS reference cells, the same tag and day; a prefix new for
    # every launch, so a cell run again uses new stores and users (known
    # issue 36). ARCHIVE is this run's, archived once below, so the
    # sub-driver gets none.
    ARCHIVE= BACKEND=inhouse LEVELS="$LEVELS" JUDGE=none TAG="$TAG" \
        TRIALS="$TRIALS" RUN_PREFIX="${RUN_PREFIX}a$(date +%H%M%S)" \
        OUTROOT="$OUTROOT/aios" bash scripts/run_pilot_v1_graphiti.sh \
        || { echo "$(date) AIOS CELLS FAILED"; exit 1; }
    # One server version and one set of digests over every file.
    (cd "$CEREBRUM" && .venv/bin/python - "$OUTROOT" <<'PYEOF') || {
import glob, json, sys
seen = {}
for path in sorted(glob.glob(f"{sys.argv[1]}/**/results_*.json",
                             recursive=True)):
    block = json.load(open(path))["experiment_metadata"].get(
        "local_models") or {}
    key = (block.get("ollama_version"), json.dumps(
        {name: m.get("digest") for name, m in
         (block.get("models") or {}).items()}, sort_keys=True))
    seen.setdefault(key, []).append(path)
print(f"server and digests: {len(seen)} distinct over "
      f"{sum(map(len, seen.values()))} files")
for key, paths in seen.items():
    print(" ", key, len(paths))
sys.exit(0 if len(seen) == 1 else 1)
PYEOF
        echo "$(date) SERVER OR DIGEST DIFFERS"; exit 1; }
    analysis --langgraph "$OUTROOT/cells" --aios "$OUTROOT/aios" \
        --november "$NOVEMBER" --users "$TRIALS" \
        --markdown "$OUTROOT/report.md" \
        --json "$OUTROOT/report.json" || exit 1
    echo "$(date) SECOND RUNTIME CELLS DONE"
fi
if [ -n "${ARCHIVE:-}" ]; then
    echo "$(date) archiving $OUTROOT to $ARCHIVE"
    "$AIOS/.venv/bin/python" scripts/archive_artifacts.py --root "$AIOS" \
        --sums --dest "$ARCHIVE" "$CEREBRUM/$OUTROOT"/* || {
        echo "$(date) ARCHIVE REFUSED: nothing copied"; exit 1; }
fi

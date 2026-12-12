#!/usr/bin/env bash
# The extractor test's dry run (Subtask 20c, docs/FULL_GRID.md): the real
# driver (scripts/run_extractor_test.sh) over the seven cells, on the
# stub model server, with no paid call and nothing leaving the machine.
#
#   bash scripts/ci/local.sh --neo4j bash AIOS/scripts/extractor_dry_run.sh
#
# It proves the plumbing, not a model: the stub's extraction is verbatim
# (tests/ci/scripted.py), so the lines hold by construction. It runs, on
# two users a cell:
#   1. window (a) as the user would first launch it: the cost statement
#      and the refusal without approval;
#   2. window (a) on the stub, then windows (b) (refused: nano did not
#      fail) and (c), then the report; (c) again, which is refused;
#   3. window (a) in a new root with a ceiling of $0.005: the stop, and
#      the refusal to go on under the same ceiling.
# The stub answers on Ollama's API, so it cannot show what Azure does
# with a request: Cerebrum's tests/agents/test_extractor_additions.py
# pins what is sent, and a window's check cells show the rest.
# Output in $CI_OUT (default ci-out/extractor_dry_run).
set -euo pipefail
AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CEREBRUM="$(dirname "$AIOS")/Cerebrum"
if [ "${GITHUB_ACTIONS:-}" != true ] && [ "${CI_LOCAL:-}" != 1 ]; then
    echo "extractor_dry_run: runs only in scripts/ci/local.sh's container" \
         "(it rewrites aios/config/config.yaml)" >&2
    exit 1
fi
OUT="${CI_OUT:-$AIOS/ci-out/extractor_dry_run}"
rm -rf "${OUT:?}"
mkdir -p "$OUT"
# Both venvs, and this Cerebrum as the kernel's SDK copy.
bash "$AIOS/scripts/ci/setup_venvs.sh"

: > "$OUT/guard.jsonl"
export AIOS_NETWORK_GUARD=1 AIOS_NETWORK_GUARD_LOG="$OUT/guard.jsonl"
export PYTHONPATH="$AIOS/tests/ci/guard"
export ANONYMIZED_TELEMETRY=False MEM0_TELEMETRY=False \
    GRAPHITI_TELEMETRY_ENABLED=false LITELLM_LOCAL_MODEL_COST_MAP=True \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 DO_NOT_TRACK=1 \
    POSTHOG_DISABLED=1
export NEO4J_URI=bolt://localhost:7687 NEO4J_USER=neo4j \
    NEO4J_PASSWORD="${NEO4J_PASSWORD:-ci-neo4j-password}"

cd "$AIOS"
"$AIOS/.venv/bin/python" scripts/ci/ci_config.py
"$AIOS/.venv/bin/python" -m tests.ci.stub_server --port 11434 \
    --log "$OUT/stub.jsonl" --model stub-nano --model stub-mini \
    --model stub-reference > "$OUT/stub.out" 2>&1 &
STUB=$!
trap 'kill "$STUB" 2>/dev/null || true' EXIT
for _ in $(seq 120); do
    (exec 3<>/dev/tcp/127.0.0.1/7687) 2>/dev/null \
        && (exec 3<>/dev/tcp/127.0.0.1/11434) 2>/dev/null && break
    sleep 1
done

status=0
expect() {  # $1 = exit status, $2 = what, then VAR=value words
    local want=$1 what=$2 got=0
    shift 2
    echo; echo "=== $what (exit $want expected)"
    env "$@" bash scripts/run_extractor_test.sh || got=$?
    echo "=== exit $got"
    [ "$got" -eq "$want" ] || { echo "=== UNEXPECTED"; status=1; }
}
RUN=results/extractor_dry_run
LOW=results/extractor_dry_run_ceiling
rm -rf "${CEREBRUM:?}/$RUN" "${CEREBRUM:?}/$LOW" \
    "${CEREBRUM:?}/results/extractor_s20c"
mkdir -p "$CEREBRUM/$RUN" "$CEREBRUM/$LOW"
STUBS="nano=ollama/stub-nano mini=ollama/stub-mini reference=ollama/stub-reference"
DRY=(DRY_RUN=1 USERS=2 "EXTRACTORS=$STUBS")

expect 3 "window (a), no approval" WINDOW=nano
expect 0 "window (a) on the stub" WINDOW=nano OUTROOT="$RUN" \
    RUN_PREFIX=dry1 "${DRY[@]}"
expect 6 "window (b) while nano has not failed" WINDOW=mini \
    OUTROOT="$RUN" RUN_PREFIX=dry2 "${DRY[@]}"
expect 0 "window (c) on the stub" WINDOW=reference OUTROOT="$RUN" \
    RUN_PREFIX=dry3 "${DRY[@]}"
expect 6 "window (c) again: nothing waits for it" WINDOW=reference \
    OUTROOT="$RUN" RUN_PREFIX=dry5 "${DRY[@]}"
expect 4 "window (a) with a \$0.005 ceiling" WINDOW=nano OUTROOT="$LOW" \
    RUN_PREFIX=dry4 CEILING=0.005 "${DRY[@]}"

expect 4 "window (a) again under the same ceiling" WINDOW=nano \
    OUTROOT="$LOW" RUN_PREFIX=dry6 CEILING=0.005 "${DRY[@]}"

cp -R "$CEREBRUM/$RUN" "$OUT/results"
cp -R "$CEREBRUM/$LOW" "$OUT/results_ceiling"
echo
if [ -s "$OUT/guard.jsonl" ]; then
    echo "=== requests would have left the machine:"
    cut -c1-300 "$OUT/guard.jsonl"
    status=1
else
    echo "=== no request left the machine (the network guard's log is empty)"
fi
echo "=== model calls the stub answered, by model:"
"$AIOS/.venv/bin/python" - "$OUT/stub.jsonl" <<'EOF'
import collections, json, sys
seen = collections.Counter(
    (e.get("model"), e.get("kind", "").split(":")[0])
    for e in map(json.loads, open(sys.argv[1])) if e.get("kind"))
for (model, kind), n in sorted(seen.items(), key=str):
    print(f"  {model} {kind}: {n}")
EOF
exit "$status"

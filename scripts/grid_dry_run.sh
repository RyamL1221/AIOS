#!/usr/bin/env bash
# The full grid's dry run (Subtask 23a, docs/FULL_GRID.md, "Build order",
# item 13): the real driver (scripts/run_grid.py) over option (c)'s 170
# cells on the stub model server, two users a cell, with no paid call and
# nothing leaving the machine.
#
#   bash scripts/ci/local.sh --neo4j bash AIOS/scripts/grid_dry_run.sh
#
# Every assistant is a stub (GPT-4o's and Llama's names too) and so is the
# extractor, so it shows the plumbing, not any model: that each cell runs
# under its own settings, that its results are taken for that cell and no
# other, and that a second launch runs nothing. The machine and the model
# server's log are not checked here (a container has neither): the local
# check cell does that. ONLY="name ..." runs some cells.
# Output in $CI_OUT (default ci-out/grid_dry_run).
set -euo pipefail
AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CEREBRUM="$(dirname "$AIOS")/Cerebrum"
if [ "${GITHUB_ACTIONS:-}" != true ] && [ "${CI_LOCAL:-}" != 1 ]; then
    echo "grid_dry_run: runs only in scripts/ci/local.sh's container (it" \
         "rewrites aios/config/config.yaml)" >&2
    exit 1
fi
OUT="${CI_OUT:-$AIOS/ci-out/grid_dry_run}"
rm -rf "${OUT:?}"
mkdir -p "$OUT"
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
    --log "$OUT/stub.jsonl" --model stub-gpt-4o --model llama3.1:8b \
    --model stub-extractor > "$OUT/stub.out" 2>&1 &
STUB=$!
trap 'kill "$STUB" 2>/dev/null || true' EXIT
for _ in $(seq 120); do
    (exec 3<>/dev/tcp/127.0.0.1/7687) 2>/dev/null \
        && (exec 3<>/dev/tcp/127.0.0.1/11434) 2>/dev/null && break
    sleep 1
done

only=()
for name in ${ONLY:-}; do only+=(--only "$name"); done
status=0
for launch in dry1 dry2; do
    echo "=== launch $launch"
    got=0
    "$AIOS/.venv/bin/python" scripts/run_grid.py --role dry_run \
        --prefix "$launch" --users 2 --root "$OUT/grid" \
        ${only[@]+"${only[@]}"} || got=$?
    echo "=== $launch: exit $got"
    [ "$got" -eq 0 ] || status=1
done
if [ -s "$OUT/guard.jsonl" ]; then
    echo "=== requests would have left the machine:"
    cut -c1-300 "$OUT/guard.jsonl"
    status=1
else
    echo "=== no request left the machine (the network guard's log is empty)"
fi
exit "$status"

#!/usr/bin/env bash
# One memory backend's CI job (docs/CI.md, Tier 1 and Tier 2).
#
#   bash scripts/ci/backend_job.sh inhouse|mem0|graphiti|amem|langgraph
#
# ``langgraph`` (Subtask 22, docs/SECOND_RUNTIME.md) is the library on
# LangGraph, on the in-house store: its end-to-end test runs the three
# LangGraph cells with no kernel (tests/ci/test_langgraph_e2e.py), and
# Cerebrum's tests of the runtime run beside it.
#
# Runs, from the AIOS checkout, with the venvs built
# (scripts/ci/setup_venvs.sh) and Cerebrum beside it:
#   1. CI's kernel config (scripts/ci/ci_config.py): backend_llm on the
#      local model server.
#   2. Tier 1 (MODEL_SERVER=stub, the default): the stub model server on
#      localhost:11434 (tests/ci/stub_server.py). Tier 2
#      (MODEL_SERVER=ollama): an Ollama already serving there, with
#      AIOS_CI_MODEL pulled.
#   3. pytest --backend <backend> over the memory tests and tests/ci:
#      the provider contract, the pipeline on the backend, and the
#      end-to-end trials (AIOS_CI_E2E=1); the job fails unless one
#      passed and none was skipped.
#   4. The network guard's log is empty (no request left the runner),
#      and with the stub, the backend's own model calls reached it.
# Everything a run leaves (junit, guard and stub logs, the trials'
# results and kernel logs) is in $CI_OUT (default ci-out/<backend>).
set -euo pipefail

BACKEND="${1:?usage: backend_job.sh inhouse|mem0|graphiti|amem|langgraph}"
AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export CEREBRUM="${CEREBRUM:-$(dirname "$AIOS")/Cerebrum}"
OUT="${CI_OUT:-$AIOS/ci-out/$BACKEND}"
MODEL_SERVER="${MODEL_SERVER:-stub}"
export AIOS_CI_TIER="${AIOS_CI_TIER:-$([ "$MODEL_SERVER" = stub ] && echo 1 || echo 2)}"
export AIOS_CI_MODEL="${AIOS_CI_MODEL:-qwen2.5:7b}"
PY="$AIOS/.venv/bin/python"
case "$BACKEND" in
    inhouse|mem0|graphiti|amem|langgraph) ;;
    *) echo "unknown backend $BACKEND" >&2; exit 1 ;;
esac
# It rewrites aios/config/config.yaml (ignored by git, so unrecoverable)
# and takes ports 11434 and 8000: only on a CI runner or in
# scripts/ci/local.sh's container.
if [ "${GITHUB_ACTIONS:-}" != true ] && [ "${CI_LOCAL:-}" != 1 ]; then
    echo "backend_job: runs only in CI or scripts/ci/local.sh (it" \
         "rewrites aios/config/config.yaml)" >&2
    exit 1
fi
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
: > "$OUT/guard.jsonl"

# No request leaves the runner (tests/ci/guard/sitecustomize.py): every
# Python process of the job, kernel and harness included.
export AIOS_NETWORK_GUARD=1
export AIOS_NETWORK_GUARD_LOG="$OUT/guard.jsonl"
export PYTHONPATH="$AIOS/tests/ci/guard${PYTHONPATH:+:$PYTHONPATH}"
# Telemetry the libraries would send (each refused by the guard anyway).
export ANONYMIZED_TELEMETRY=False MEM0_TELEMETRY=False \
    GRAPHITI_TELEMETRY_ENABLED=false LITELLM_LOCAL_MODEL_COST_MAP=True \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 DO_NOT_TRACK=1 \
    POSTHOG_DISABLED=1
export AIOS_CI_E2E=1 AIOS_CI_OUT="$OUT/e2e"
if [ "$BACKEND" = graphiti ]; then
    export NEO4J_URI="${NEO4J_URI:-bolt://localhost:7687}"
    export NEO4J_USER="${NEO4J_USER:-neo4j}"
    export NEO4J_PASSWORD="${NEO4J_PASSWORD:-ci-neo4j-password}"
fi

cd "$AIOS"
"$PY" scripts/ci/ci_config.py --model "$AIOS_CI_MODEL"

wait_for() {  # $1 = what, $2 = seconds, then the command to poll
    local what=$1 seconds=$2 i
    shift 2
    for ((i = 0; i < seconds; i++)); do
        "$@" >/dev/null 2>&1 && return 0
        sleep 1
    done
    echo "backend_job: $what not ready after ${seconds}s" >&2
    return 1
}

STUB=""
cleanup() { [ -n "$STUB" ] && kill "$STUB" 2>/dev/null || true; }
trap cleanup EXIT
if [ "$MODEL_SERVER" = stub ]; then
    : > "$OUT/stub.jsonl"
    "$PY" -m tests.ci.stub_server --port 11434 --log "$OUT/stub.jsonl" \
        --model "$AIOS_CI_MODEL" > "$OUT/stub.out" 2>&1 &
    STUB=$!
fi
wait_for "the model server" 60 curl -sf http://localhost:11434/api/version
if [ "$BACKEND" = graphiti ]; then
    wait_for "Neo4j" 120 "$PY" -c \
        "import socket; socket.create_connection(('127.0.0.1', 7687), 1)"
fi

status=0
"$PY" -m pytest tests/modules/memory tests/ci --backend "$BACKEND" \
    -p no:cacheprovider -q -rs --junitxml="$OUT/junit.xml" || status=$?

# Cerebrum's tests of the backend's native locus need its service too
# (Cerebrum tests/agents/test_native_<backend>.py): the same rule, one
# passed and none skipped.
CEREBRUM_TESTS=("tests/agents/test_native_$BACKEND.py")
[ "$BACKEND" = langgraph ] && CEREBRUM_TESTS=(
    tests/agents/test_langgraph_runtime.py
    tests/agents/test_second_runtime_analysis.py
    tests/agents/test_writer_formats.py
    tests/agents/test_assistant_chat_seam.py)
if [ -f "$CEREBRUM/${CEREBRUM_TESTS[0]}" ]; then
    (cd "$CEREBRUM" && AIOS_ROOT="$AIOS" .venv/bin/python -m pytest \
        "${CEREBRUM_TESTS[@]}" -p no:cacheprovider -q -rs \
        --junitxml="$OUT/junit-cerebrum.xml") || status=$?
    "$PY" - "$OUT/junit-cerebrum.xml" <<'PYEOF' || status=1
import sys
import xml.etree.ElementTree as ET
suite = ET.parse(sys.argv[1]).getroot().iter("testsuite")
tests = skipped = 0
for s in suite:
    tests += int(s.get("tests", 0))
    skipped += int(s.get("skipped", 0))
print(f"backend_job: Cerebrum native tests: {tests} run, {skipped} skipped")
sys.exit(1 if tests == 0 or skipped else 0)
PYEOF
fi

if [ -s "$OUT/guard.jsonl" ]; then
    echo "backend_job: requests would have left the runner:" >&2
    "$PY" -c 'import json,sys
for line in open(sys.argv[1]):
    e = json.loads(line); print(" ", e["pid"], e["kind"], e["target"])' \
        "$OUT/guard.jsonl" >&2
    status=1
fi
if [ "$MODEL_SERVER" = stub ]; then
    # The backend's own model calls reached the stub.
    case "$BACKEND" in
        inhouse) kind='"kind": "embed"' ;;
        mem0) kind='"kind": "mem0"' ;;
        graphiti) kind='"kind": "graphiti:' ;;
        amem) kind='"kind": "amem"' ;;
        langgraph) kind='"kind": "assistant"' ;;
    esac
    calls=$(grep -c "$kind" "$OUT/stub.jsonl" || true)
    echo "backend_job: $calls $BACKEND model call(s) reached the stub"
    [ "$calls" -gt 0 ] || status=1
    if [ "$BACKEND" = langgraph ]; then  # and the store's embeddings
        embeds=$(grep -c '"kind": "embed"' "$OUT/stub.jsonl" || true)
        echo "backend_job: $embeds embedding call(s) reached the stub"
        [ "$embeds" -gt 0 ] || status=1
    fi
fi
exit "$status"

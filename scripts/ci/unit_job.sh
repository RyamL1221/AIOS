#!/usr/bin/env bash
# A repository's unit suite as CI runs it (docs/CI.md, Tier 1).
#
#   bash scripts/ci/unit_job.sh aios|cerebrum
#
# The suite of that checkout (the set DEV_STATUS's test baselines name;
# the directories outside it are the upstream live-service tests, see
# docs/CI.md), under the network guard (no request
# leaves the runner: a test that makes one fails, and the job fails when
# the guard's log is not empty), with no model server and no Neo4j: the
# backend tests skip here and run in the backend jobs. AIOS runs with
# the example config; Cerebrum with AIOS beside it. Output (junit, the
# guard's log) in $CI_OUT (default ci-out/unit-<repo>).
set -euo pipefail

REPO="${1:?usage: unit_job.sh aios|cerebrum}"
AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CEREBRUM="${CEREBRUM:-$(dirname "$AIOS")/Cerebrum}"
OUT="${CI_OUT:-$AIOS/ci-out/unit-$REPO}"
mkdir -p "$OUT"
OUT="$(cd "$OUT" && pwd)"
: > "$OUT/guard.jsonl"

export AIOS_NETWORK_GUARD=1 AIOS_NETWORK_GUARD_LOG="$OUT/guard.jsonl"
export PYTHONPATH="$AIOS/tests/ci/guard${PYTHONPATH:+:$PYTHONPATH}"
export ANONYMIZED_TELEMETRY=False MEM0_TELEMETRY=False \
    GRAPHITI_TELEMETRY_ENABLED=false LITELLM_LOCAL_MODEL_COST_MAP=True \
    HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 DO_NOT_TRACK=1 \
    POSTHOG_DISABLED=1
export AIOS_ROOT="$AIOS"

case "$REPO" in
    aios) cd "$AIOS"
          [ -f aios/config/config.yaml ] \
              || cp aios/config/config.yaml.example aios/config/config.yaml
          SET=(tests/modules/memory tests/modules/syscall
               tests/modules/scheduler tests/modules/llm/test_decoding.py
               tests/modules/llm/test_served_model.py
               tests/environment tests/ci)
          # A service-gated test no backend job runs fails the job.
          ORPHANS=(--orphan-skips) ;;
    cerebrum) cd "$CEREBRUM"
          # Its service-gated tests (test_native_<backend>.py) run in
          # the backend jobs (backend_job.sh).
          SET=(tests/test_live_kernel_guard.py tests/agents) ;;
    *) echo "unknown repository $REPO" >&2; exit 1 ;;
esac

status=0
.venv/bin/python -m pytest "${SET[@]}" ${ORPHANS[@]+"${ORPHANS[@]}"} \
    -p no:cacheprovider -q -rfEs --junitxml="$OUT/junit.xml" || status=$?
if [ -s "$OUT/guard.jsonl" ]; then
    echo "unit_job: requests would have left the runner:" >&2
    cut -c1-300 "$OUT/guard.jsonl" >&2
    status=1
fi
exit "$status"

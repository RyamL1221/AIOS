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
# other, and that a second launch runs nothing. Then one cell of each
# locus and backend again as Slurm jobs, four at once, through stand-ins
# for sbatch and squeue (tests/ci/slurm): that jobs side by side share
# nothing, and that each gives what it gave alone. The machine and the
# model server's log are not checked here (a container has neither), and
# every job uses the one stub server and the one Neo4j: the local check
# cell starts its own. ONLY="name ..." runs some cells, SLURM_ONLY others
# through the stand-ins. Last, the single-allocation mode (Subtask 23b):
# one job of eight GPUs runs ALLOC_ONLY's cells, eight at once; it is
# killed outright once some are complete, as a lost node would end it,
# and submitted again, which finishes the rest.
# Output in $CI_OUT (default ci-out/grid_dry_run).
set -euo pipefail
AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
CEREBRUM="$(dirname "$AIOS")/Cerebrum"
if [ "${GITHUB_ACTIONS:-}" != true ] && [ "${CI_LOCAL:-}" != 1 ]; then
    echo "grid_dry_run: runs only in scripts/ci/local.sh's container (it" \
         "starts a stub model server on Ollama's port)" >&2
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

echo "=== Slurm's stand-in, four jobs at once"
export PATH="$AIOS/tests/ci/slurm:$PATH" FAKE_SLURM="$OUT/queue"
cat > "$OUT/site.json" <<SITE
{"ollama": {}, "neo4j": {}, "env_file": "/nowhere", "scratch": "/tmp/grid",
 "slurm": {"gres": "gpu:1", "max_hours": 12, "max_jobs": 4,
           "max_paid_jobs": 4}}
SITE
only=()
for name in ${SLURM_ONLY-v1_qwen_mem0_kernel_h1 v1_qwen_graphiti_native_h2 \
        v2_qwen_inhouse_kernel_h2 v2_qwen_inhouse_replicated_h2 \
        v2_qwen_inhouse_native_h2 v2_qwen_mem0_replicated_h0 \
        v2_qwen_graphiti_kernel_h2 v2_qwen_amem_kernel_h0}; do
    only+=(--only "$name")
done
got=0
if [ "${#only[@]}" -gt 0 ]; then
    got=8
    while [ "$got" -eq 8 ]; do
        got=0
        "$AIOS/.venv/bin/python" scripts/run_grid.py --role dry_run \
            --prefix sl --users 2 --root "$OUT/grid_slurm" --where slurm \
            --site "$OUT/site.json" "${only[@]}" > "$OUT/pass.txt" || got=$?
        grep -E '^[0-9-]+ [0-9:]+ ' "$OUT/pass.txt" \
            | grep -v "queued or running" || true
        sleep 3
    done
    echo "=== Slurm's stand-in: exit $got"
    [ "$got" -eq 0 ] || status=1
    "$AIOS/.venv/bin/python" - "$OUT" <<'SAME' || status=1
import json, re, sys
from pathlib import Path
out, bad = Path(sys.argv[1]), 0
for path in sorted(out.glob("grid_slurm/cells/*/results_*.json")):
    alone = out / "grid" / "cells" / path.parent.name / path.name
    if not alone.exists():
        continue
    if "_graphiti_" in path.parent.name:
        # One full-text index for all users: a user's facts are ranked by
        # words' frequency over everyone's, so by what ran before in the
        # one Neo4j here (known issue 68). A real job has its own.
        print(f"{path.parent.name}: not compared (a shared Neo4j)")
        continue
    # The stub repeats a block's lines, the time of writing in them.
    a, b = ([re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+|\[\d{12}\]", "WHEN", json.dumps([
                t["trial_index"], t.get("assistant_response"),
                [p.get("observed") for p in t.get("probe_results") or ()]]))
             for t in json.loads(p.read_text())["conditions"][0]["trials"]]
            for p in (path, alone))
    bad += a != b
    print(f"{path.parent.name}: " + ("as alone" if a == b else "DIFFERS"))
sys.exit(bool(bad))
SAME
    [ -z "$(ls -A /tmp/grid)" ] || { echo "scratch is not empty"; status=1; }
fi

echo "=== one allocation, eight cells at once"
cat > "$OUT/alloc_site.json" <<SITE
{"ollama": {}, "neo4j": {}, "env_file": "/nowhere", "scratch": "/tmp/grid",
 "quota": [{"path": "$OUT", "budget_bytes": 20000000000}],
 "slurm": {"gres": "gpu:1", "gpu_type": "stub", "gpus": 8,
           "max_hours": null, "max_jobs": 1, "max_paid_jobs": 8}}
SITE
only=()
for name in ${ALLOC_ONLY-v1_qwen_inhouse_kernel_h0 v1_qwen_inhouse_kernel_h1 \
        v1_qwen_inhouse_kernel_h2 v1_qwen_inhouse_replicated_h0 \
        v1_qwen_inhouse_native_h0 v1_qwen_mem0_kernel_h0 \
        v1_qwen_mem0_replicated_h2 v2_qwen_amem_kernel_h0 \
        v2_qwen_inhouse_kernel_h0 v2_qwen_inhouse_kernel_h2 \
        v2_qwen_inhouse_replicated_h2 v2_qwen_inhouse_native_h2 \
        v2_qwen_mem0_kernel_h0 v2_qwen_amem_replicated_h0 \
        v2_qwen_inhouse_kernel_no_memory stress_qwen_inhouse_kernel_n6conc}
do
    only+=(--only "$name")
done
alloc() {
    "$AIOS/.venv/bin/python" scripts/run_grid.py --role dry_run \
        --prefix "$1" --users 2 --root "$OUT/grid_alloc" --where slurm \
        --site "$OUT/alloc_site.json" --submit-allocation "${only[@]}" \
        | grep -E '^[0-9-]+ [0-9:]+ '
}
ended() {  # until no allocation of the stand-in runs
    while bash "$AIOS/tests/ci/slurm/squeue" | grep -q .; do sleep 2; done
}
complete() { ls "$OUT"/grid_alloc/cells/*/cell.json 2>/dev/null | wc -l; }
if [ "${#only[@]}" -gt 0 ]; then
    alloc a1
    # A quarter of the cells, then the kill.
    until [ "$(complete)" -ge $(( (${#only[@]} + 7) / 8 )) ]; do
        if ! bash "$AIOS/tests/ci/slurm/squeue" | grep -q .; then
            echo "=== the allocation ended first:"
            tail -20 "$OUT"/grid_alloc/allocations/slurm-*.out
            exit 1
        fi
        sleep 2
    done
    echo "=== $(complete) cells complete: the allocation is killed outright"
    pkill -9 -f "$OUT/grid_alloc" || true
    pkill -9 -f "runtime.launch:app" || true
    sleep 3
    alloc a2
    ended
    for log in "$OUT"/grid_alloc/allocations/slurm-*.out; do
        echo "--- ${log##*/}"
        grep -E '^[0-9-]+ [0-9:]+ ' "$log" | cut -c21- \
            | grep -v "^start \|MB;" | uniq
    done
    "$AIOS/.venv/bin/python" - "$OUT" <<'SAME' || status=1
import json, re, sys
from pathlib import Path
out, bad = Path(sys.argv[1]), 0
root = out / "grid_alloc"
cells = sorted(root.glob("cells/*/cell.json"))
asides = {}
for why in root.glob("set_aside/*/why.json"):
    asides.setdefault(json.loads(why.read_text())[0], []).append(
        why.parent.name)
print(f"{len(cells)} cells complete; set aside or moved away:",
      {k: len(v) for k, v in asides.items()} or "none")
bad += set(asides) - {"the allocation ended"} != set()
most = 0
for mark in cells:
    folder = mark.parent
    beside = json.loads((folder / "concurrency.json").read_text())
    most = max(most, beside["beside_max"] + 1)
    if folder.name.endswith("n6conc") and beside["beside_max"]:
        print(f"{folder.name} ran beside {beside['beside']}")
        bad += 1
    path, = folder.glob("results_*.json")
    alone = out / "grid" / "cells" / folder.name / path.name
    if not alone.exists() or "_graphiti_" in folder.name:
        continue
    a, b = ([re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+|\[\d{12}\]", "WHEN", json.dumps([
                t["trial_index"], t.get("assistant_response"),
                [p.get("observed") for p in t.get("probe_results") or ()]]))
             for t in json.loads(p.read_text())["conditions"][0]["trials"]]
            for p in (path, alone))
    bad += a != b
    if a != b:
        print(f"{folder.name}: DIFFERS from the cell run alone")
print(f"at most {most} cells at once; each as it ran alone: "
      + ("no" if bad else "yes"))
sys.exit(bool(bad))
SAME
fi
if [ -s "$OUT/guard.jsonl" ]; then
    echo "=== requests would have left the machine:"
    cut -c1-300 "$OUT/guard.jsonl"
    status=1
else
    echo "=== no request left the machine (the network guard's log is empty)"
fi
exit "$status"

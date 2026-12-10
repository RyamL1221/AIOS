#!/bin/bash
# Subtask 21: the LongMemEval cells (docs/EXTERNAL_BENCHMARK.md,
# "Decisions (Subtask 21, step 1)", "Calibration", "Extension",
# "Procedure"). Qwen (qwen2.5:7b, local), in-house, decision 8's
# settings: k 10, a 2,000-token budget, threshold 0.0, the compact
# block, ages in sessions, supersession off, the full kernel.
#
#   MODE=calibration: kernel_h0 and no_memory_h0 on the calibration's
#     40 questions, then the primary judge on both, then the
#     calibration's report (its threshold decides; the driver stops).
#   MODE=fc: the eight cells on the functional check's 8 questions
#     (the schedule's ``functional_check``), then FC1-FC11, FC13; FC12
#     (the judge route, live) with JUDGE=fc12.
#   MODE=fc12: FC12's live judge-route check (one call per judge on two
#     of the FC run's answers; OUTROOT is the FC run's).
#   CLAUDE_BATCH, when set, is a Claude batch already submitted for the
#     window's items: it is collected, not submitted again.
#   MODE=scored: the eight cells on the 210, refused unless both repos
#     are at the tag neurips-subtask-21-code (TAG).
#   MODE=extension: the rule's four cells on the extension's 30 (R3).
#   Every judge window states each judge's cost and stops (exit 3)
#     unless JUDGE_SPEND_APPROVED=1: the user approves each paid window.
#   MODE=judge: a fresh kernel with memory off, then each judge on the
#     cells of OUTROOT (the primary on every judged cell, gpt-5.4 and
#     Claude on the rule's four), then the rule. JUDGES picks judges.
#   MODE=extension_judge: every judge on the extension's four cells
#     (OUTROOT), then the rule at 240 per judge (rule_240_<judge>.json),
#     each cell's scored file (PRIOR, the scored run's OUTROOT) merged
#     with its extension file and both windows' labels read; and each
#     other judge's agreement with the primary over both windows.
#
# One fresh kernel per cell, with a store directory of its own (the
# kernel's chroma_inhouse.path, the agents' CEREBRUM_*_MEMORY_DIR, under
# .lme_stores/$RUN_PREFIX/<cell>-<time>); config.yaml restored byte for byte at
# exit. Both repos must have no tracked change. Resumable: a cell whose
# results are complete at the current commits is skipped; an unfinished
# one is moved aside (recorded in $OUTROOT/attempts.log) and run whole
# again. ARCHIVE, when set, is a new directory OUTROOT (with the derived
# file, R4) is copied into through scripts/archive_artifacts.py.
#
# Run from the AIOS repo, detached, on power, the lid open:
#   OUT=results/lme_v1_calibration; mkdir -p ../Cerebrum/$OUT
#   MODE=calibration RUN_PREFIX=lmecal1 OUTROOT=$OUT \
#     nohup caffeinate -i bash scripts/run_lme_v1.sh > ../Cerebrum/$OUT/driver.log 2>&1 &
set -u
AIOS="$(pwd)"
CEREBRUM="$AIOS/../Cerebrum"
"$AIOS/.venv/bin/python" "$AIOS/scripts/check_conflict_copies.py" || exit 1
CONFIG="aios/config/config.yaml"
MODE="${MODE:?set MODE}"
[ -n "${RUN_PREFIX:-}" ] || { echo "set RUN_PREFIX" >&2; exit 1; }
[ -n "${OUTROOT:-}" ] || { echo "set OUTROOT" >&2; exit 1; }
[ -z "${ARCHIVE:-}" ] || [ ! -e "$ARCHIVE" ] || {
    echo "$ARCHIVE exists: set a new ARCHIVE" >&2; exit 1; }
TAG="${TAG:-neurips-subtask-21-code}"
OUT="$CEREBRUM/$OUTROOT"
LOGS="$OUT/logs"
STORES="$AIOS/.lme_stores/$RUN_PREFIX"
MEMORY_OPS='add_memory: agent=|retrieve_memory result|Injection pipeline|Stored conversation memory|Injected [0-9]+ memories|MEMORY QUERY RECEIVED|forget_memory: agent=|list_memory: agent='
KERNEL=""
REQUIRE_TAG=()
ROLE=scored
TRIALS_ARG=()
case "$MODE" in
    calibration)
        CELLS="kernel_h0 no_memory_h0"; ROLE=calibration ;;
    fc)
        CELLS="kernel_h0 replicated_h0 native_h0 single_writer_h0 no_memory_h0 kernel_h2 replicated_h2 native_h2"
        FC=$(cd "$CEREBRUM" && .venv/bin/python -c "import json; from benchmarks.shared_memory import lme_schedule as s; print(','.join(map(str, json.loads(s.PATH.read_text())['functional_check'])))")
        TRIALS_ARG=(--trials "$FC") ;;
    scored)
        CELLS="${CELLS:-kernel_h0 replicated_h0 native_h0 single_writer_h0 no_memory_h0 kernel_h2 replicated_h2 native_h2}"
        REQUIRE_TAG=(--require-tag "$TAG") ;;
    extension)
        CELLS="kernel_h0 replicated_h0 kernel_h2 replicated_h2"
        ROLE=extension; REQUIRE_TAG=(--require-tag "$TAG") ;;
    judge|fc12) CELLS="" ;;
    extension_judge)
        [ -n "${PRIOR:-}" ] || { echo "set PRIOR (the scored run's OUTROOT)" >&2; exit 1; }
        CELLS="" ;;
    *) echo "MODE must be calibration, fc, fc12, scored, extension, judge or extension_judge" >&2
       exit 1 ;;
esac

clean() {
    git -C "$1" diff --quiet HEAD || {
        echo "$1 has tracked changes" >&2; return 1; }
    git -C "$1" rev-parse HEAD
}
HARNESS_COMMIT=$(clean "$CEREBRUM") || exit 1
KERNEL_COMMIT=$(clean "$AIOS") || exit 1
echo "$(date) $MODE: Cerebrum $HARNESS_COMMIT AIOS $KERNEL_COMMIT"

SAVED="$(mktemp)"
cp "$CONFIG" "$SAVED"
mkdir -p "$LOGS"
stop_kernel() {
    [ -n "$KERNEL" ] && { kill "$KERNEL" 2>/dev/null; wait "$KERNEL" 2>/dev/null; }
    KERNEL=""
}
finish() { stop_kernel; cp "$SAVED" "$CONFIG"; rm -f "$SAVED"; }
trap finish EXIT

mode() {  # decision 8's settings, the full kernel
    "$AIOS/.venv/bin/python" scripts/set_memory_mode.py "$CONFIG" \
        --provider in-house "$@" --recency session \
        --barrier-timeout-ms 60000 --k 10 --budget 2000 \
        --supersession off --write-quota off --ablate none
}

KLOG=""
start_kernel() {  # $1 = log name
    if lsof -nP -iTCP:8000 -sTCP:LISTEN > /dev/null 2>&1; then
        echo "port 8000 is in use: stop that process first" >&2; exit 1
    fi
    KLOG="$LOGS/kernel_$1_$(date +%Y%m%dT%H%M%S).log"
    (set -a; . "$AIOS/.env"; set +a
     exec "$AIOS/.venv/bin/python" -m uvicorn runtime.launch:app \
        --host 127.0.0.1 --port 8000) > "$KLOG" 2>&1 &
    KERNEL=$!
    until curl -s -m 2 localhost:8000/status > /dev/null; do
        kill -0 "$KERNEL" 2>/dev/null || { echo "kernel died"; exit 1; }
        sleep 2
    done
}

cell_done() {  # $1 = results file: complete at the current commits
    [ -f "$1" ] && python3 - "$1" "$HARNESS_COMMIT" "$KERNEL_COMMIT" <<'EOF'
import json, sys
b = json.load(open(sys.argv[1]))
ok = (b.get("complete") and not b.get("failed_trials")
      and b["commits"] == {"harness": sys.argv[2], "kernel": sys.argv[3]})
sys.exit(0 if ok else 1)
EOF
}

check_log() {  # $1 = cell kind, $2 = kernel log
    case $1 in
        replicated|native)
            ops=$(grep -cE "$MEMORY_OPS" "$2")
            echo "$(date) $1 kernel_memory_ops=$ops"
            [ "$ops" -eq 0 ] || { echo "$(date) MEMORY OPS IN KERNEL LOG"; exit 1; } ;;
        *)
            turns=$(grep -c "Stored conversation memory" "$2")
            echo "$(date) $1 stored_conversation_turns=$turns"
            [ "$turns" -eq 0 ] || { echo "$(date) CONSUMER TURNS STORED"; exit 1; } ;;
    esac
}

run_cell() {  # $1 = cell name (kind_hH)
    local name=$1 kind=${1%_h*} h=${1##*_h}
    local dir="$OUT/$name" file="$OUT/$name/results_$name.json"
    cell_done "$file" && { echo "$(date) skip $name"; return 0; }
    if [ -e "$dir" ]; then
        local aside="$dir.attempt-$(date +%Y%m%dT%H%M%S)"
        mv "$dir" "$aside"
        echo "$(date) $name: unfinished attempt moved to $aside" \
            | tee -a "$OUT/attempts.log"
    fi
    # A store of its own for every attempt (a re-run starts empty).
    local store="$STORES/$name-$(date +%Y%m%dT%H%M%S)"
    [ ! -e "$store" ] || { echo "$store exists: a store is fresh per cell" >&2; exit 1; }
    mkdir -p "$store"
    echo "$(date) $name: store $store" >> "$OUT/attempts.log"
    case $kind in
        replicated|native) mode --kernel-memory off --inhouse-path "$store/kernel" ;;
        *) mode --kernel-memory on --extract off --inhouse-path "$store/kernel" ;;
    esac
    start_kernel "$name"
    echo "$(date) start $name"
    (set -a; . "$AIOS/.env"; set +a
     export CEREBRUM_NATIVE_MEMORY_DIR="$store/native"
     export CEREBRUM_REPLICATED_MEMORY_DIR="$store/replicated"
     export AIOS_ROOT="$AIOS"
     cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_run \
        --cell "$kind" --h "$h" --role "$ROLE" \
        ${TRIALS_ARG[@]+"${TRIALS_ARG[@]}"} \
        ${REQUIRE_TAG[@]+"${REQUIRE_TAG[@]}"} \
        --run-id "$RUN_PREFIX-$name" --output "$dir" \
        > "$LOGS/$name.log" 2>&1)
    local status=$?
    stop_kernel
    check_log "$kind" "$KLOG"
    [ $status -eq 0 ] && cell_done "$file" || {
        echo "$(date) FAILED $name (status $status)"; exit 1; }
    echo "$(date) done $name"
}

judge_cells() {  # $1 = judge, $2... = cells: label their answers
    local judge=$1; shift
    local files=()
    for c in "$@"; do files+=("$OUT/$c/results_$c.json"); done
    (set -a; . "$AIOS/.env"; set +a; export AIOS_ROOT="$AIOS"
     cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_judge \
        judge --judge "$judge" --cells "${files[@]}" \
        ${CLAUDE_BATCH:+--claude-batch "$CLAUDE_BATCH"} \
        --out "$OUT/labels_$judge.jsonl") >> "$LOGS/judge_$judge.log" 2>&1 || {
        echo "$(date) JUDGE $judge INCOMPLETE"; exit 1; }
    echo "$(date) judge $judge done"
}

cells_of() {  # $1 = judge, $2 = judged cells, $3 = the rule's cells
    case $1 in primary) echo "$2" ;; *) echo "$3" ;; esac
}

judge_window() {  # $1 = judged cells, $2 = the rule's cells
    # Standing rule 7: every judge here is paid (Azure, Anthropic). The
    # window states each judge's cost (no call) and runs only with the
    # user's yes for this window: JUDGE_SPEND_APPROVED=1.
    local judge c files
    for judge in ${JUDGES:-primary gpt54 claude}; do
        files=()
        for c in $(cells_of "$judge" "$1" "$2"); do
            files+=("$OUT/$c/results_$c.json")
        done
        (cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_judge \
            cost --judge "$judge" --cells "${files[@]}") | tail -1
    done
    [ "${JUDGE_SPEND_APPROVED:-}" = 1 ] || {
        echo "$(date) judge window: awaiting the user's approval (JUDGE_SPEND_APPROVED=1)"
        exit 3; }
    mode --kernel-memory off
    start_kernel judge
    for judge in ${JUDGES:-primary gpt54 claude}; do
        judge_cells "$judge" $(cells_of "$judge" "$1" "$2")
    done
    stop_kernel
}

# The derived file regenerated from the pinned source, checked by hash.
(cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.longmemeval build) \
    || { echo "$(date) DERIVED FILE REFUSED"; exit 1; }

for cell in $CELLS; do
    run_cell "$cell"
done

analysis() {  # $1 = command, $2 = out, $3.. = cells
    local cmd=$1 out=$2; shift 2
    local files=()
    for c in "$@"; do files+=("$OUT/$c/results_$c.json"); done
    (cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_analysis \
        "$cmd" --cells "${files[@]}" --labels "$OUT/labels_primary.jsonl" \
        --out "$OUT/$out") > "$LOGS/$cmd.log" 2>&1
}

case "$MODE" in
    calibration)
        JUDGES=primary judge_window "kernel_h0 no_memory_h0" ""
        analysis calibration calibration.json kernel_h0 no_memory_h0 \
            || { echo "$(date) CALIBRATION ANALYSIS FAILED"; exit 1; }
        python3 - "$OUT/calibration.json" <<'EOF'
import json, sys, time
b = json.load(open(sys.argv[1]))
power = {k: round(v, 2) for k, v in b["power"].items()}
print(time.strftime("%c"), "calibration:", b["decision"], "g",
      round(b["g"], 3), "f", round(b["f"], 3), "power", power)
EOF
        ;;
    fc)
        analysis fc fc.json $CELLS || true
        echo "$(date) functional check: passed=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['passed'])" "$OUT/fc.json")" ;;
    fc12)  # FC12's live judge-route check, on the FC run's answers
        fc12_run() {
            (set -a; . "$AIOS/.env"; set +a; export AIOS_ROOT="$AIOS"
             cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_judge \
                fc12 --cells "$OUT/kernel_h0/results_kernel_h0.json" \
                ${CLAUDE_BATCH:+--claude-batch "$CLAUDE_BATCH"} \
                --out "$OUT/fc12") >> "$LOGS/fc12.log" 2>&1
        }
        if [ "${JUDGE_SPEND_APPROVED:-}" != 1 ]; then
            fc12_run; tail -2 "$LOGS/fc12.log"
            echo "$(date) fc12: awaiting the user's approval (JUDGE_SPEND_APPROVED=1)"
            exit 3
        fi
        mode --kernel-memory off
        start_kernel fc12
        fc12_run; status=$?
        stop_kernel
        echo "$(date) fc12: $([ $status -eq 0 ] && echo passed || echo FAILED)"
        [ $status -eq 0 ] || exit 1 ;;
    judge)
        judged="kernel_h0 replicated_h0 native_h0 no_memory_h0 kernel_h2 replicated_h2 native_h2"
        judge_window "$judged" "kernel_h0 replicated_h0 kernel_h2 replicated_h2"
        all=""
        for c in $judged single_writer_h0; do [ -e "$OUT/$c" ] && all="$all $c"; done
        analysis rule rule.json $all || { echo "$(date) RULE ANALYSIS FAILED"; exit 1; }
        echo "$(date) outcome: $(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['rule']['outcome'])" "$OUT/rule.json")" ;;
    extension_judge)  # R3: the four rule cells' new answers, then 240
        four="kernel_h0 replicated_h0 kernel_h2 replicated_h2"
        judge_window "$four" "$four"
        PRIOR_OUT="$CEREBRUM/$PRIOR"
        for judge in ${JUDGES:-primary gpt54 claude}; do  # those judged
            files=()
            for c in $four; do
                files+=("$PRIOR_OUT/$c/results_$c.json" "$OUT/$c/results_$c.json")
            done
            (cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_analysis \
                rule --cells "${files[@]}" \
                --labels "$PRIOR_OUT/labels_$judge.jsonl" "$OUT/labels_$judge.jsonl" \
                --out "$OUT/rule_240_$judge.json") > "$LOGS/rule_240_$judge.log" 2>&1 || {
                echo "$(date) RULE AT 240 FAILED ($judge)"; exit 1; }
            [ "$judge" = primary ] && continue
            (cd "$CEREBRUM" && .venv/bin/python -m benchmarks.shared_memory.lme_analysis \
                agreement \
                --labels "$PRIOR_OUT/labels_primary.jsonl" "$OUT/labels_primary.jsonl" \
                --other "$PRIOR_OUT/labels_$judge.jsonl" "$OUT/labels_$judge.jsonl" \
                --out "$OUT/agreement_240_$judge.json") > "$LOGS/agreement_240_$judge.log" 2>&1 || {
                echo "$(date) AGREEMENT AT 240 FAILED ($judge)"; exit 1; }
        done
        case " ${JUDGES:-primary} " in
            *" primary "*) echo "$(date) outcome at 240: $(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['rule']['outcome'])" "$OUT/rule_240_primary.json")" ;;
            *) echo "$(date) the primary judge did not run: the rule's outcome is not computed" ;;
        esac ;;
esac
echo "$(date) LME $MODE DONE"
if [ -n "${ARCHIVE:-}" ]; then
    mkdir -p "$OUT/derived"
    cp "$CEREBRUM/benchmarks/shared_memory/data/longmemeval/lme_v1.jsonl" \
        "$CEREBRUM/benchmarks/shared_memory/data/longmemeval/MANIFEST.json" \
        "$OUT/derived/"
    echo "$(date) archiving $OUTROOT to $ARCHIVE"
    "$AIOS/.venv/bin/python" scripts/archive_artifacts.py --root "$AIOS" \
        --sums --dest "$ARCHIVE" "$OUT"/* || {
        echo "$(date) ARCHIVE REFUSED: nothing copied"; exit 1; }
fi

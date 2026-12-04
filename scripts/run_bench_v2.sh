#!/bin/bash
# Subtasks 14 and 15: benchmark v2 runs (docs/BENCHMARK_V2.md,
# "Functional check and smoke"). For each model:
#   phase kmem0: Mem0 (infer), kernel injection on, extraction off:
#                kernel_shared
#   phase kinh:  in-house, kernel injection on, extraction off:
#                kernel_shared
#   phase agent: kernel memory off: replicated_mem0, replicated_inhouse,
#                native_mem0, native_inhouse; 0 kernel memory ops checked
#   phases kmem0_ns, kinh_ns, agent_ns: the same kernels with the
#                ablation supersession: off (memory.supersession off before
#                Subtask 19), for the no_supersession control
#                (kernel_shared; replicated_mem0, replicated_inhouse)
#   Graphiti (Subtask 16, docs/GRAPHITI_BACKEND.md), chosen with PHASES:
#   phase kgra:  Graphiti, kernel injection on, extraction off:
#                kernel_shared
#   phase agent_gra: a Graphiti kernel with memory off:
#                replicated_graphiti, native_graphiti; 0 kernel memory
#                ops checked
#   phases kgra_ns, agent_gra_ns: the no_supersession control
#                (kernel_shared; replicated_graphiti)
#   A-MEM (Subtask 17, docs/AMEM_BACKEND.md), chosen with PHASES:
#   phase kamem: A-MEM, kernel injection on, extraction off: kernel_shared
#   phase agent_amem: an A-MEM kernel with memory off: replicated_amem,
#                native_amem; 0 kernel memory ops checked
#   phases kamem_ns, agent_amem_ns: the no_supersession control
#                (kernel_shared; replicated_amem)
# Every phase runs with session ages on (memory.block_recency true, unit
# session), the write barrier at 60 s, k 30 and a 300-token budget (since
# Amendment 6 the budget, not the cap, limits a kernel or replicated
# block; the harness keeps native consumers at k 10), set through
# set_memory_mode.py; a probe writes nothing (Amendment 3: the
# kernel's auto_extract is off, the agents skip their probe writes);
# supersession is exclude (Amendment 4); the harness's pre-flight
# refuses any other setting (supersession only in kernel and replicated
# cells: native runs none). Since Subtask 19 (docs/ABLATION.md) the
# controls no_delete, no_visibility, writer_scoped and no_supersession
# are kernel ablation switches (memory.ablate, set through
# set_memory_mode.py --ablate), which the pre-flight compares with the
# run's: within a phase, the cells of each control run on a fresh
# kernel of their own with its switch, the others on the full kernel.
#
#   MODE=functional: pilot_v2 users 0-4, no judge, conditions h0, h2
#     (the seeded cycle) and the controls no_memory (kernel in-house
#     only: the guessing floor does not depend on the locus), no_delete
#     (every cell), no_visibility (native only), writer_scoped (kernel and
#     replicated) and no_supersession (kernel and replicated, _ns phases).
#   MODE=smoke: pilot_v2's 30 users, h0, judge v2 on the integration
#     probe.
#   MODE=decision (Subtask 20, Amendment 10's functional check of the
#     decision probe): pilot_v2 users 0-4, no judge, h0 and no_memory in
#     every cell, writer_scoped (kernel and replicated), no_supersession
#     (kernel and replicated, _ns phases) and the fault wrong_user (every
#     cell). Mem0 needs Azure (its extraction): PHASES and METHODS pick
#     the in-house cells alone.
#   DATASET (default pilot_v2) names the harness's dataset; TRIALS users
#     of it run (Amendment 10's no-memory check over every user:
#     MODE=decision DATASET=users_v2 TRIALS=150 CONDITIONS=no_memory
#     PHASES=kinh).
#
# Code: both repos must have no tracked change; every finished cell must
# record exactly the current commits (no -dirty) and have no failed
# trial, or the driver stops. One fresh kernel per model, phase and
# ablation, on a port that must be free first; config.yaml restored byte for byte at
# exit. Resumable: a finished cell is skipped, an unfinished one is
# re-run whole. RUN_PREFIX and OUTROOT are required. OUTROOT, a path
# relative to the Cerebrum checkout, is the run's own, new for every
# run, and a resume keeps it: in a reused OUTROOT an unfinished cell is
# overwritten, and one finished at the current commits is skipped and
# counted as this run's; and at the end of each phase, and for a phase
# a resumed launch finds finished, the checks read every kernel log of
# the phase in $OUTROOT/logs, earlier launches' included (move a
# discarded attempt's logs out before resuming). RUN_PREFIX is new for
# every run and every resume: the stores and tombstones a run leaves
# are not reset (known issue 36).
# METHODS, when set, runs only those methods' cells (Amendment 6's
# re-verification ran the kernel and replicated cells); a phase none
# of whose methods it names must be left out of PHASES.
# ARCHIVE, when set, is a new directory the run's OUTROOT (results, logs,
# and the driver's own log when written there) is copied into at the
# end, with SHA256SUMS, through scripts/archive_artifacts.py, which
# refuses the copy when a file holds a configured key value: then the
# driver fails and nothing is copied (Subtask 17). The archived driver
# log ends before the archive's own lines.
# Run from the AIOS repo, detached, the driver's log in OUTROOT:
#   OUT=results/bench_v2_functional_f16; mkdir -p ../Cerebrum/$OUT
#   MODE=functional RUN_PREFIX=f16 OUTROOT=$OUT ARCHIVE=../repo-artifacts/Cerebrum/bench_v2_functional_f16 nohup bash scripts/run_bench_v2.sh > ../Cerebrum/$OUT/driver.log 2>&1 &
set -u
AIOS="$(pwd)"
CEREBRUM="$AIOS/../Cerebrum"
# No run while an iCloud conflict copy exists under the checkouts: it is
# an old version of a file beside the current one (Subtask 20b).
"$AIOS/.venv/bin/python" "$AIOS/scripts/check_conflict_copies.py" || exit 1
# Every kernel trial runs in a kernel session (Subtask 20b, G6);
# KERNEL_SESSIONS=off only for the check that sessions move no
# number.
KERNEL_SESSIONS="${KERNEL_SESSIONS:-on}"
CONFIG="aios/config/config.yaml"
MODE="${MODE:-functional}"
case "$MODE" in
    functional)
        TRIALS="${TRIALS:-5}"
        CONDITIONS="${CONDITIONS:-h0 h2 no_memory no_delete no_visibility writer_scoped no_supersession}"
        JUDGE_ARGS=(--no-judge)
        PHASES="${PHASES:-kmem0 kinh agent kmem0_ns kinh_ns agent_ns}" ;;
    smoke)
        TRIALS="${TRIALS:-30}"
        CONDITIONS="${CONDITIONS:-h0}"
        JUDGE_ARGS=(--judge-model "gpt-5.4:azure")
        PHASES="${PHASES:-kmem0 kinh agent}" ;;
    decision)
        TRIALS="${TRIALS:-5}"
        CONDITIONS="${CONDITIONS:-h0 no_memory writer_scoped no_supersession wrong_user}"
        JUDGE_ARGS=(--no-judge)
        PHASES="${PHASES:-kmem0 kinh agent kmem0_ns kinh_ns agent_ns}" ;;
    *) echo "MODE must be functional, smoke or decision" >&2; exit 1 ;;
esac
[ -n "${RUN_PREFIX:-}" ] || {
    echo "set RUN_PREFIX, new for every run (known issue 36)" >&2; exit 1; }
[ -n "${OUTROOT:-}" ] || {
    echo "set OUTROOT, the run's own (a resume keeps it)" >&2; exit 1; }
LOGS="$CEREBRUM/$OUTROOT/logs"
[ -z "${ARCHIVE:-}" ] || [ ! -e "$ARCHIVE" ] || {
    echo "$ARCHIVE exists: set a new ARCHIVE" >&2; exit 1; }
DATASET="${DATASET:-pilot_v2}"
MODELS="${MODELS:-qwen}"
# Any kernel memory request: none in an agent phase.
MEMORY_OPS='add_memory: agent=|retrieve_memory result|Injection pipeline|Stored conversation memory|Injected [0-9]+ memories|MEMORY QUERY RECEIVED|forget_memory: agent=|list_memory: agent='
# The read guard's warnings (Amendment 4): a carrier escaped the forget.
GUARD='Selection guard dropped|Listing withheld|Read withheld'
KERNEL=""

clean() {  # $1 = repo: prints HEAD, or fails on tracked changes
    git -C "$1" diff --quiet HEAD || {
        echo "$1 has tracked changes" >&2; return 1; }
    git -C "$1" rev-parse HEAD
}
HARNESS_COMMIT=$(clean "$CEREBRUM") || exit 1
KERNEL_COMMIT=$(clean "$AIOS") || exit 1

SAVED="$(mktemp)"
cp "$CONFIG" "$SAVED"
mkdir -p "$LOGS"
stop_kernel() {
    [ -n "$KERNEL" ] && { kill "$KERNEL" 2>/dev/null; wait "$KERNEL" 2>/dev/null; }
    KERNEL=""
}
finish() { stop_kernel; cp "$SAVED" "$CONFIG"; rm -f "$SAVED"; }
trap finish EXIT
ABLATE=none
mode() {  # the kernel's ablation from $ABLATE (none: the full kernel)
    "$AIOS/.venv/bin/python" scripts/set_memory_mode.py "$CONFIG" "$@" \
        --recency session --barrier-timeout-ms 60000 --k 30 --budget 300 \
        --supersession exclude --ablate "$ABLATE"
}
ablation_of() {  # $1 = condition: its kernel ablation switch, or none
    case "$1" in
        no_delete) echo "forget_scope=none" ;;
        writer_scoped) echo "forget_scope=writer" ;;
        no_visibility) echo "visibility" ;;
        no_supersession) echo "supersession" ;;
        *) echo "none" ;;
    esac
}
cell_done() {
    python3 "$AIOS/scripts/pilot_cell_done.py" "$1" "$TRIALS" --strict \
        --commit "$HARNESS_COMMIT" --kernel-commit "$KERNEL_COMMIT"
}
assistant_of() {
    case "$1" in
        gpt4o) echo "gpt-4o:azure" ;; qwen) echo "qwen2.5:7b:ollama" ;;
        *) echo "unknown model $1" >&2; exit 1 ;;
    esac
}

KLOG=""
start_kernel() {  # $1 = log name; a resume never overwrites a log
    if lsof -nP -iTCP:8000 -sTCP:LISTEN > /dev/null 2>&1; then
        echo "port 8000 is in use: stop that process first" >&2; exit 1
    fi
    local stamp n=1
    stamp=$(date +%Y%m%dT%H%M%S)
    KLOG="$LOGS/kernel_$1_$stamp.log"
    # A phase may start several kernels (one per ablation): never two
    # on one log.
    while [ -e "$KLOG" ]; do
        KLOG="$LOGS/kernel_$1_${stamp}_$n.log"; n=$((n + 1))
    done
    "$AIOS/.venv/bin/python" -m uvicorn runtime.launch:app \
        --host 127.0.0.1 --port 8000 > "$KLOG" 2>&1 &
    KERNEL=$!
    until curl -s -m 2 localhost:8000/status > /dev/null; do
        kill -0 "$KERNEL" 2>/dev/null || { echo "kernel died"; exit 1; }
        sleep 2
    done
}

applies() {  # $1 = condition, $2 = phase, $3 = method
    case "$2" in  # the _ns phases run no_supersession only
        *_ns) [ "$1" = no_supersession ]; return ;;
    esac
    case "$1" in
        # The guessing floor: kernel in-house only, but in every cell
        # for the decision check (Amendment 10, D2).
        no_memory) [ "$MODE" = decision ] || [ "$2" = kinh ] ;;
        no_visibility) case "$3" in native_*) true ;; *) false ;; esac ;;
        writer_scoped) case "$3" in native_*) false ;; *) true ;; esac ;;
        no_supersession) false ;;  # its own phases
        *) true ;;
    esac
}
condition_args() {  # $1 = condition
    case "$1" in
        h0) echo "--heterogeneity 0" ;;
        h2) echo "--heterogeneity 2" ;;
        no_memory|no_delete|no_visibility|writer_scoped|no_supersession)
            echo "--heterogeneity 0 --control $1" ;;
        wrong_user) echo "--heterogeneity 0 --fault wrong_user" ;;
        *) echo "unknown condition $1" >&2; exit 1 ;;
    esac
}

cell_path() { echo "$OUTROOT/$1/$2/$3_$4"; }  # model phase condition method

run_cell() {  # $1 = model, $2 = phase, $3 = method, $4 = condition, [$5 = provider]
    local model=$1 phase=$2 method=$3 cond=$4 provider=${5:-}
    local cell; cell=$(cell_path "$model" "$phase" "$cond" "$method")
    local file="$CEREBRUM/$cell/results_$method.json"
    local name="${model}_${phase}_${method}_$cond"
    cell_done "$file" && { echo "$(date) skip $name"; return 0; }
    local check=()
    [ -n "$provider" ] && check=(--provider "$provider")
    echo "$(date) start $name"
    (set -a; . "$AIOS/.env"; set +a
     export CEREBRUM_NATIVE_MEMORY_DIR="$CEREBRUM/.native_memory/$RUN_PREFIX"
     export CEREBRUM_REPLICATED_MEMORY_DIR="$CEREBRUM/.replicated_memory/$RUN_PREFIX"
     # The harness imports aios from its venv and refuses another checkout's.
     export AIOS_ROOT="$AIOS"
     # shellcheck disable=SC2046
     cd "$CEREBRUM" && .venv/bin/python \
        -m benchmarks.shared_memory.run_evaluation \
        --kernel-sessions "$KERNEL_SESSIONS" \
        --dataset "$DATASET" --trials "$TRIALS" --method "$method" \
        ${check[@]+"${check[@]}"} --assistant-model "$(assistant_of "$model")" \
        "${JUDGE_ARGS[@]}" $(condition_args "$cond") \
        --run-id "$RUN_PREFIX-$model-$phase-$method-$cond" \
        --output "$cell" > "$LOGS/$name.log" 2>&1) || {
        echo "$(date) FAILED $name"; exit 1;
    }
    cell_done "$file" || { echo "$(date) INCOMPLETE $name"; exit 1; }
    echo "$(date) done $name"
}

methods_of() {  # $1 = phase; with $METHODS set, only those methods
    local all method
    case "$1" in
        kmem0|kinh|kmem0_ns|kinh_ns) all="kernel_shared" ;;
        agent) all="replicated_mem0 replicated_inhouse native_mem0 native_inhouse" ;;
        agent_ns) all="replicated_mem0 replicated_inhouse" ;;
        kgra|kgra_ns) all="kernel_shared" ;;
        agent_gra) all="replicated_graphiti native_graphiti" ;;
        agent_gra_ns) all="replicated_graphiti" ;;
        kamem|kamem_ns) all="kernel_shared" ;;
        agent_amem) all="replicated_amem native_amem" ;;
        agent_amem_ns) all="replicated_amem" ;;
    esac
    for method in $all; do
        case " ${METHODS:-$all} " in *" $method "*) echo "$method" ;; esac
    done
}

check_phase() {  # $1 = model, $2 = phase: every kernel log of the phase
    # in $LOGS, earlier launches' included (`_2`: kmem0 never matches
    # kmem0_ns); counts are summed through cat, as grep -c over several
    # files prints one count per file.
    local model=$1 phase=$2
    set -- "$LOGS"/kernel_${model}_${phase}_2*.log
    [ -e "$1" ] || { echo "$(date) NO KERNEL LOG $model $phase"; exit 1; }
    case $phase in
    agent|agent_ns|agent_gra|agent_gra_ns|agent_amem|agent_amem_ns)
        ops=$(cat "$@" | grep -cE "$MEMORY_OPS")
        echo "$(date) $model $phase kernel_memory_ops=$ops"
        [ "$ops" -eq 0 ] || { echo "$(date) MEMORY OPS IN KERNEL LOG"; exit 1; } ;;
    *)  # Amendment 3: the kernel stored no probe turn
        turns=$(cat "$@" | grep -c "Stored conversation memory")
        echo "$(date) $model $phase stored_conversation_turns=$turns"
        [ "$turns" -eq 0 ] || { echo "$(date) PROBE TURNS STORED"; exit 1; }
        # Amendment 4: reported here, judged by the analysis.
        guard=$(cat "$@" | grep -cE "$GUARD")
        echo "$(date) $model $phase guard_warnings=$guard" ;;
    esac
}

group_needed() {  # $1 = model, $2 = phase, $3 = ablation: true if a
    # cell of a condition with that ablation is unfinished
    local model=$1 phase=$2 ablation=$3
    for cond in $CONDITIONS; do
        [ "$(ablation_of "$cond")" = "$ablation" ] || continue
        for method in $(methods_of "$phase"); do
            applies "$cond" "$phase" "$method" || continue
            cell_done "$CEREBRUM/$(cell_path "$model" "$phase" "$cond" "$method")/results_$method.json" || return 0
        done
    done
    return 1
}

phase_mode() {  # $1 = phase: set its mode (with $ABLATE) and $provider
    case $1 in
        kmem0|kmem0_ns) mode --provider mem0 --kernel-memory on --extract off
               provider=mem0 ;;
        kinh|kinh_ns)  mode --provider in-house --kernel-memory on --extract off
               provider=in-house ;;
        agent|agent_ns) mode --provider mem0 --kernel-memory off; provider="" ;;
        kgra|kgra_ns) mode --provider graphiti --kernel-memory on --extract off
               provider=graphiti ;;
        agent_gra|agent_gra_ns)
               mode --provider graphiti --kernel-memory off; provider="" ;;
        kamem|kamem_ns) mode --provider amem --kernel-memory on --extract off
               provider=amem ;;
        agent_amem|agent_amem_ns)
               mode --provider amem --kernel-memory off; provider="" ;;
        *) echo "unknown phase $1" >&2; exit 1 ;;
    esac
}

for model in $MODELS; do
    for phase in $PHASES; do
        case $phase in  # an unknown phase stops here
            kmem0|kinh|agent|kgra|agent_gra|kamem|agent_amem) ;;
            kmem0_ns|kinh_ns|agent_ns|kgra_ns|agent_gra_ns) ;;
            kamem_ns|agent_amem_ns) ;;
            *) echo "unknown phase $phase" >&2; exit 1 ;;
        esac
        # Each ablation the phase's conditions need, in their order.
        ablations=""
        for cond in $CONDITIONS; do
            case " $ablations " in
                *" $(ablation_of "$cond") "*) ;;
                *) ablations="$ablations $(ablation_of "$cond")" ;;
            esac
        done
        ran=""
        for ABLATE in $ablations; do
            group_needed "$model" "$phase" "$ABLATE" || continue
            phase_mode "$phase"
            start_kernel "${model}_$phase"
            for cond in $CONDITIONS; do
                [ "$(ablation_of "$cond")" = "$ABLATE" ] || continue
                for method in $(methods_of "$phase"); do
                    applies "$cond" "$phase" "$method" || continue
                    run_cell "$model" "$phase" "$method" "$cond" "$provider"
                done
            done
            stop_kernel
            ran=1
        done
        [ -n "$ran" ] || echo "$(date) skip $model $phase"
        check_phase "$model" "$phase"
    done
done
echo "$(date) BENCH V2 $MODE DONE"
if [ -n "${ARCHIVE:-}" ]; then
    echo "$(date) archiving $OUTROOT to $ARCHIVE"
    "$AIOS/.venv/bin/python" scripts/archive_artifacts.py --root "$AIOS" \
        --sums --dest "$ARCHIVE" "$CEREBRUM/$OUTROOT"/* || {
        echo "$(date) ARCHIVE REFUSED: nothing copied"; exit 1; }
fi

#!/bin/bash
# Subtask 20c, step 2: one window of the extractor test
# (docs/FULL_GRID.md, "Decided", 3, and "The test (step 2)"). The cells,
# the windows, the order and the rule are Cerebrum's
# benchmarks/shared_memory/extractor_test.py.
#
#   WINDOW=nano       (a) gpt-5.4-nano, ceiling $10
#   WINDOW=mini       (b) gpt-5.4-mini, ceiling $35, only if nano failed
#   WINDOW=reference  (c) gpt-4o, ceiling $99, only once a candidate has
#                     passed every absolute line
#
# Every launch prints the window's cost statement, then refuses a window
# out of order (exit 6). It makes no call before the user's yes for that
# window: without EXTRACTOR_SPEND_APPROVED=<the window's name> it stops
# (exit 3). A yes for one window opens no other. After a stop at the
# ceiling only a yes for a higher one goes on: nano:15 is $15.
#
# Per cell: a fresh kernel (kernel_shared, Qwen, no judge) with the
# window's model as memory.backend_llm, users 90 on; config.yaml is
# restored byte for byte at exit. A candidate's window starts with one
# user (89) on each backend, read only for whether its calls work. Then,
# for a candidate, its absolute lines after each cell: the first broken
# one ends the window (exit 5). It also stops:
#   exit 4  before a user that could take the window's ledger
#           ($OUTROOT/$WINDOW/spend.jsonl) past the ceiling: ask;
#   exit 7  when a cell that ran cannot be read (a trial failed on
#           something other than the extractor's reply, two served
#           models, ...): look before going on;
#   exit 8  when the provider refused or dropped a call: that cell is
#           set aside unread, since such a call is not the model's loss.
# Resumable: a complete cell is skipped, whatever was committed since;
# one a crash left without results runs whole again. A cell whose results
# cannot be read, or that exit 8 set aside, runs again, and is paid for
# again, only when the user says so, RERUN=<cell>: a second draw must not
# be the driver's choice. The window stops, and a launch is refused, when
# the code the cells run on, config.yaml or the local model server has
# changed since the test's first cell. What any cell spent stays in the ledger, so OUTROOT is the one
# directory of the three windows, results/extractor_s20c, under Cerebrum;
# RUN_PREFIX is new for every launch (known issue 36).
#
# Run from the AIOS repo, detached, on power, the lid open:
#   OUT=results/extractor_s20c; mkdir -p ../Cerebrum/$OUT
#   WINDOW=nano EXTRACTOR_SPEND_APPROVED=nano RUN_PREFIX=x20a \
#     nohup caffeinate -i bash scripts/run_extractor_test.sh \
#     >> ../Cerebrum/$OUT/driver_nano.log 2>&1 &
#
# DRY_RUN=1 (scripts/extractor_dry_run.sh only: CI's container, the stub
# model server, the network guard on): USERS users per cell, each
# window's model replaced by a stub's (EXTRACTORS, "window=ollama/name"
# words), priced as the window's own; CEILING may lower the ceiling. It
# needs no approval, as it cannot reach a paid model: it is refused when
# the window's own model is not a local one, or the guard is not loaded.
set -u
AIOS="$(pwd)"
CEREBRUM="$AIOS/../Cerebrum"
CONFIG="aios/config/config.yaml"
# Every kernel trial runs in a kernel session (Subtask 20b, G6).
KERNEL_SESSIONS="${KERNEL_SESSIONS:-on}"
[ "$KERNEL_SESSIONS" = on ] || {
    echo "the test runs in kernel sessions: unset KERNEL_SESSIONS" >&2
    exit 1; }
WINDOW="${WINDOW:?set WINDOW: nano, mini or reference}"
case "$WINDOW" in nano|mini|reference) ;;
    *) echo "WINDOW must be nano, mini or reference" >&2; exit 1 ;; esac
DRY_RUN="${DRY_RUN:-0}"
RESULTS=results/extractor_s20c
OUTROOT="${OUTROOT:-$RESULTS}"
[ "$DRY_RUN" = 1 ] || [ "$OUTROOT" = "$RESULTS" ] || {
    echo "OUTROOT is $RESULTS: another would start the ledger anew" >&2
    exit 1; }
ROOT="$CEREBRUM/$OUTROOT"
OPTIONS=()
if [ "$DRY_RUN" = 1 ]; then
    [ "$OUTROOT" != "$RESULTS" ] || {
        echo "DRY_RUN needs an OUTROOT of its own" >&2; exit 1; }
    "$AIOS/.venv/bin/python" -c 'import sys, socket
guard = sys.modules.get("sitecustomize")
sys.exit(0 if getattr(guard, "_installed", False) else 1)' || {
        echo "DRY_RUN needs the network guard loaded (PYTHONPATH and" \
             "AIOS_NETWORK_GUARD=1)" >&2; exit 1; }
    for pair in ${EXTRACTORS:?DRY_RUN needs EXTRACTORS}; do
        case "$pair" in *=ollama/*) OPTIONS+=(--extractor "$pair") ;;
            *) echo "DRY_RUN: $pair is not a local model" >&2; exit 1 ;; esac
    done
    OPTIONS+=(--users "${USERS:-2}")
elif [ -n "${EXTRACTORS:-}${USERS:-}${CEILING:-}" ]; then
    echo "EXTRACTORS, USERS and CEILING are DRY_RUN's only" >&2; exit 1
fi

rule() {  # extractor_test.py, from the Cerebrum checkout
    (export AIOS_ROOT="$AIOS"
     cd "$CEREBRUM" && .venv/bin/python \
        -m benchmarks.shared_memory.extractor_test "$@")
}
read -r EXTRACTOR WINDOW_CEILING PRICED_AS <<< "$(rule window \
    --window "$WINDOW" ${OPTIONS[@]+"${OPTIONS[@]}"})"
[ -n "${PRICED_AS:-}" ] || { echo "no window settings" >&2; exit 1; }
if [ "$DRY_RUN" = 1 ]; then
    case "$EXTRACTOR" in ollama/*) ;;
        *) echo "DRY_RUN: $WINDOW's model is $EXTRACTOR, not a local" \
                "one: name it in EXTRACTORS" >&2; exit 1 ;; esac
fi
# The user's yes: the window's name, and its ceiling when they raised it.
APPROVED="${EXTRACTOR_SPEND_APPROVED:-}"
case "$APPROVED" in
    "$WINDOW":*[!0-9]*) APPROVED="" ;;  # not whole dollars
    "$WINDOW":[1-9]*) WINDOW_CEILING="${APPROVED#*:}"; APPROVED=$WINDOW ;;
esac
WINDOW_CEILING="${CEILING:-$WINDOW_CEILING}"
echo "$(date) window $WINDOW (DRY_RUN=$DRY_RUN)"
rule cost --window "$WINDOW" --root "$OUTROOT" \
    --ceiling "$WINDOW_CEILING" || exit 1
rule gate --window "$WINDOW" --root "$OUTROOT" \
    ${OPTIONS[@]+"${OPTIONS[@]}"} || exit $?
if [ "$DRY_RUN" != 1 ] && [ "$APPROVED" != "$WINDOW" ]; then
    echo "NOT APPROVED: no call was made. After the user's yes for this" \
         "window, relaunch with EXTRACTOR_SPEND_APPROVED=$WINDOW"
    exit 3
fi

# A window that stopped at a ceiling goes on only under a higher one.
STOPPED="$ROOT/$WINDOW/stopped_at_ceiling"
if [ -s "$STOPPED" ] && ! python3 -c 'import sys
sys.exit(0 if float(sys.argv[1]) > float(sys.argv[2]) else 1)' \
        "$WINDOW_CEILING" "$(tail -1 "$STOPPED")"; then
    echo "stopped at its ceiling of \$$(tail -1 "$STOPPED"): ask the user" \
         "for a higher one (EXTRACTOR_SPEND_APPROVED=$WINDOW:<dollars>), and" \
         "for the cell it cut, which is bought again whole (RERUN=<cell>)"
    exit 4
fi
[ -n "${RUN_PREFIX:-}" ] || {
    echo "set RUN_PREFIX, new for every launch (known issue 36)" >&2
    exit 1; }
# A cell run again under its own prefix would meet its earlier tombstones,
# and its deletion probe would pass without testing the forget.
if grep -qxF "$RUN_PREFIX" "$ROOT/$WINDOW/launches" 2>/dev/null; then
    echo "RUN_PREFIX $RUN_PREFIX was used by an earlier launch" >&2
    exit 1
fi
"$AIOS/.venv/bin/python" "$AIOS/scripts/check_conflict_copies.py" || exit 1
# The kernel runs the installed SDK copy: a stale one records no served
# model and no A-MEM count, and the first cell would be paid for and
# unreadable (the dry run found it).
"$AIOS/.venv/bin/python" -m pytest -q -p no:cacheprovider \
    tests/environment/test_cerebrum_sdk_consistency.py > /dev/null || {
    echo "the AIOS venv's Cerebrum copy is stale: reinstall it" >&2
    exit 1; }
clean() {  # $1 = repo: prints HEAD, or fails on tracked changes
    if [ "$DRY_RUN" != 1 ]; then
        git -C "$1" diff --quiet HEAD
        case $? in
            0) ;;
            1) echo "$1 has tracked changes" >&2; return 1 ;;
            *) echo "git diff in $1 failed: no answer about its tree" >&2
               return 1 ;;
        esac
    fi
    git -C "$1" rev-parse HEAD
}
HARNESS_COMMIT=$(clean "$CEREBRUM") || exit 1
KERNEL_COMMIT=$(clean "$AIOS") || exit 1
echo "$(date) Cerebrum $HARNESS_COMMIT AIOS $KERNEL_COMMIT"
# What the cells run on, per repo. Documents, tests, the LongMemEval
# cells and the rule itself (extractor_test.py) are not in it.
CEREBRUM_CODE=(cerebrum benchmarks/shared_memory requirements-lock.txt
    ':(exclude)benchmarks/shared_memory/extractor_test.py'
    ':(exclude)benchmarks/shared_memory/lme_*'
    ':(exclude)benchmarks/shared_memory/*.md')
AIOS_CODE=(aios runtime scripts/set_memory_mode.py requirements-lock.txt
    ':(exclude)aios/config/config.yaml.example')
same_code() {  # $1, $2 = a harness and a kernel commit; the working
    # trees' code against them (a document may change during a run)
    [ "$DRY_RUN" = 1 ] && return 0
    code_as_at "$CEREBRUM" "$1" "${CEREBRUM_CODE[@]}" || return $?
    code_as_at "$AIOS" "$2" "${AIOS_CODE[@]}"
}
code_as_at() {  # $1 = repo, $2 = commit, the rest = paths: 0 the same,
    # 1 changed, 2 git failed (said here): no answer either way (23c)
    local repo=$1 commit=$2 status
    shift 2
    if ! git -C "$repo" cat-file -e "$commit^{commit}" 2>/dev/null; then
        echo "the recorded commit $commit is not in $repo: for example," \
             "a cell recorded before the history rewrite of 2026-12-16" \
             "names an old hash (docs/COMMIT_MAP.md maps it). Ask." >&2
        return 2
    fi
    git -C "$repo" diff --quiet "$commit" -- "$@"
    status=$?
    if [ "$status" -gt 1 ]; then
        echo "git diff in $repo failed (exit $status). Ask." >&2
        return 2
    fi
    return "$status"
}
# $ROOT/ran_at: the commits of every cell that was read, in any window.
# A check, or a cell set aside, is not there: the code may be fixed after
# one, as long as nothing has been read.
if [ -s "$ROOT/ran_at" ]; then
    while read -r harness kernel <&3; do
        same_code "$harness" "$kernel"
        case $? in
            0) ;;
            1) echo "the code changed since a cell ran ($harness," \
                    "$kernel): its cells and new ones are not" \
                    "comparable. Ask." >&2
               exit 1 ;;
            *) exit 1 ;;  # git's reason is said above
        esac
    done 3< <(sort -u "$ROOT/ran_at")
fi
frozen() {  # $1 = name, $2 = value: as at the test's first cell
    local file="$ROOT/$1"
    if [ ! -e "$file" ]; then
        mkdir -p "$ROOT"; echo "$2" > "$file"
    elif [ "$(cat "$file")" != "$2" ]; then
        echo "$1 changed since the test's first cell: new cells could not" \
             "be compared with those. Ask." >&2
        exit 1
    fi
}
server() {  # the local model server: its version, the models' digests
    curl -s -m 5 localhost:11434/api/version
    echo
    curl -s -m 5 localhost:11434/api/tags | python3 -c 'import json, sys
try:
    tags = json.load(sys.stdin)["models"]
except ValueError:
    tags = []
for m in sorted(tags, key=lambda m: m["name"]):
    if m["name"] in ("qwen2.5:7b", "nomic-embed-text:latest"):
        print(m["name"], m["digest"])'
}
SERVER="$(server)"
case "$SERVER" in
    *version*nomic-embed-text:latest\ *qwen2.5:7b\ *) ;;
    *) echo "the local model server does not answer, or lacks qwen2.5:7b" \
            "or nomic-embed-text" >&2; exit 1 ;;
esac
frozen config_sha256 "$(shasum -a 256 < "$CONFIG" 2>/dev/null \
    || sha256sum < "$CONFIG")"
frozen model_server "$SERVER"
LEDGER="$ROOT/$WINDOW/spend.jsonl"
LOGS="$ROOT/$WINDOW/logs"
mkdir -p "$LOGS"
LEDGER="$(cd "$(dirname "$LEDGER")" && pwd)/spend.jsonl"
echo "$RUN_PREFIX" >> "$ROOT/$WINDOW/launches"

# A call that failed: any error LiteLLM raises (Azure's 403 and 500 are
# litellm.APIError), or the OpenAI client's own.
PROVIDER_ERRORS='litellm\.([A-Za-z]+Error|Timeout)|AzureException|Error code: [45][0-9][0-9]|RateLimitError|BadGatewayError|APIConnectionError|APITimeoutError|InternalServerError|ServiceUnavailableError|AuthenticationError|PermissionDeniedError|BadRequestError|NotFoundError|UnprocessableEntityError'
KERNEL=""
SAVED="$(mktemp)"
cp "$CONFIG" "$SAVED"
stop_kernel() {
    [ -n "$KERNEL" ] && { kill "$KERNEL" 2>/dev/null; wait "$KERNEL" 2>/dev/null; }
    KERNEL=""
}
finish() { stop_kernel; cp "$SAVED" "$CONFIG"; rm -f "$SAVED"; }
trap finish EXIT

mode() {  # $1 = v1 or v2, $2 = provider: the benchmark's settings
    # v2's are run_bench_v2.sh's; v1's are the pilots', recorded in
    # their results (k 10, 2,000 tokens, no ages, supersession off, the
    # kernel storing its own chat turns), with the 60 s barrier of the
    # Graphiti pilot.
    case "$1" in
        v2) set -- "$2" off session 30 300 exclude ;;
        v1) set -- "$2" on off 10 2000 off ;;
    esac
    "$AIOS/.venv/bin/python" scripts/set_memory_mode.py "$CONFIG" \
        --provider "$1" --kernel-memory on --extract "$2" --recency "$3" \
        --barrier-timeout-ms 60000 --k "$4" --budget "$5" \
        --supersession "$6" --write-quota off --ablate none \
        --backend-llm "$EXTRACTOR"
}

KLOG=""
start_kernel() {  # $1 = cell
    if lsof -nP -iTCP:8000 -sTCP:LISTEN > /dev/null 2>&1; then
        echo "port 8000 is in use: stop that process first" >&2; exit 1
    fi
    KLOG="$LOGS/kernel_$1_$(date +%Y%m%dT%H%M%S).log"
    local loop=()
    # uvloop connects past the network guard.
    [ "$DRY_RUN" = 1 ] && loop=(--loop asyncio)
    "$AIOS/.venv/bin/python" -m uvicorn runtime.launch:app \
        --host 127.0.0.1 --port 8000 ${loop[@]+"${loop[@]}"} \
        > "$KLOG" 2>&1 &
    KERNEL=$!
    until curl -s -m 2 localhost:8000/status > /dev/null; do
        kill -0 "$KERNEL" 2>/dev/null || { echo "kernel died"; exit 1; }
        sleep 2
    done
}

state_of() {  # $1 = cell: absent, complete, or why it cannot be read
    [ -e "$ROOT/$WINDOW/$1/not_again" ] && {
        echo "set aside: provider errors, or the code changed or could not be compared"; return 0; }
    rule state --window "$WINDOW" --root "$OUTROOT" --cell "$1" \
        ${OPTIONS[@]+"${OPTIONS[@]}"}
}
set_aside() {  # $1 = cell: never overwritten, never read again
    local to="$ROOT/$WINDOW/set_aside/$1_$(date +%Y%m%dT%H%M%S)"
    mkdir -p "$(dirname "$to")"
    mv "$ROOT/$WINDOW/$1" "$to"
    echo "$(date) set aside $1: $2"
}

mark() {  # $1 = cell: set aside, and not to run again by itself
    mkdir -p "$ROOT/$WINDOW/$1"
    : > "$ROOT/$WINDOW/$1/not_again"
}

run_cell() {  # name benchmark provider first users variant
    local name=$1 benchmark=$2 provider=$3 first=$4 users=$5 variant=$6
    local state; state=$(state_of "$name")
    case "$state" in
        complete) echo "$(date) skip $name"; return 0 ;;
        absent)  # a crash wrote no results
            [ -e "$ROOT/$WINDOW/$name" ] && set_aside "$name" "no results" ;;
        *)  if [ "${RERUN:-}" != "$name" ]; then
                echo "$(date) UNREADABLE $name: ${state:-no state}. It" \
                     "runs again only on the user's word: RERUN=$name"
                exit 7
            fi
            set_aside "$name" "RERUN: $state" ;;
    esac
    local writers=(--heterogeneity 0)
    [ "$variant" = - ] || writers=(--variants "$variant")
    cp "$SAVED" "$CONFIG"
    mode "$benchmark" "$provider" || exit 1
    start_kernel "$name"
    echo "$(date) start $name"
    (# The container of the dry run has no .env, and needs none.
     [ "$DRY_RUN" = 1 ] || { set -a; . "$AIOS/.env"; set +a; }
     export AIOS_ROOT="$AIOS"
     cd "$CEREBRUM" && .venv/bin/python \
        -m benchmarks.shared_memory.run_evaluation \
        --kernel-sessions "$KERNEL_SESSIONS" --dataset "users_$benchmark" \
        --first-user "$first" --trials "$users" --method kernel_shared \
        --provider "$provider" --extractor "$EXTRACTOR" \
        --assistant-model "qwen2.5:7b:ollama" --no-judge "${writers[@]}" \
        --backend-ledger "$LEDGER" --backend-ceiling "$WINDOW_CEILING" \
        --backend-priced-as "$PRICED_AS" \
        --run-id "$RUN_PREFIX-$WINDOW-$name" \
        --output "$OUTROOT/$WINDOW/$name" > "$LOGS/$name.log" 2>&1)
    local status=$?
    stop_kernel
    same_code "$HARNESS_COMMIT" "$KERNEL_COMMIT"
    local compared=$?
    if [ "$compared" -ne 0 ]; then
        # Changed, or not comparable (git failed): either way not read.
        local why="code changed" said="CODE CHANGED"
        if [ "$compared" -gt 1 ]; then
            why="code not compared: git failed"; said="CODE NOT COMPARED"
        fi
        [ -e "$ROOT/$WINDOW/$name" ] && set_aside "$name" "$why"
        mark "$name"
        echo "$(date) $said during $name: it is not read"; exit 1
    fi
    # None of these is in any recorded kernel log of the four backends'
    # smokes. A write such a call lost can also break an absolute line,
    # so the cell is not read at all.
    local refused
    refused=$(cat "$KLOG" "$LOGS/$name.log" | grep -cE "$PROVIDER_ERRORS")
    if [ "$refused" -gt 0 ]; then
        [ -e "$ROOT/$WINDOW/$name" ] && set_aside "$name" "provider errors"
        mark "$name"
        echo "$(date) PROVIDER ERRORS in $name: $refused lines"
        cat "$KLOG" "$LOGS/$name.log" | grep -E "$PROVIDER_ERRORS" \
            | cut -c1-300 | sort | uniq -c | sort -rn | head -3
        echo "it runs again, and is paid for again, on RERUN=$name"
        exit 8
    fi
    if [ "$status" -eq 4 ]; then
        grep "STOPPED AT THE CEILING" "$LOGS/$name.log"
        if grep -q '"unknown_spend": true' "$LOGS/$name.log"; then
            echo "$(date) UNKNOWN SPEND in $name: find it out and write it" \
                 "into $LEDGER"
        else
            echo "$(date) CEILING in $name: stop and ask"
            echo "$WINDOW_CEILING" >> "$STOPPED"
        fi
    elif [ "$status" -eq 5 ]; then
        grep "STOPPED AT A FAILED TRIAL" "$LOGS/$name.log"
    elif [ "$status" -ne 0 ]; then
        echo "$(date) FAILED $name"; exit 1
    fi
    # The cells so far: a broken absolute line ends a candidate's window.
    # It is read before the ceiling's stop, which a break outranks.
    rule absolute --window "$WINDOW" --root "$OUTROOT" \
        ${OPTIONS[@]+"${OPTIONS[@]}"}
    local lines=$?
    state=$(state_of "$name")
    case "$name:$state" in
        check_*) ;;
        *:complete) echo "$HARNESS_COMMIT $KERNEL_COMMIT" >> "$ROOT/ran_at" ;;
    esac
    if [ "$lines" -eq 5 ] && [ "$WINDOW" != reference ]; then
        echo "$(date) $WINDOW FAILED an absolute line: the window ends"
        exit 5
    fi
    [ "$status" -eq 4 ] && exit 4
    case "$lines:$state" in
        0:complete|5:complete) ;;  # the reference's own break is reported
        *) echo "$(date) UNREADABLE $name: $state. Look before going on"
           exit 7 ;;
    esac
    echo "$(date) done $name"
}

while read -r name benchmark provider first users variant <&3; do
    run_cell "$name" "$benchmark" "$provider" "$first" "$users" "$variant"
done 3<<< "$(rule cells --window "$WINDOW" ${OPTIONS[@]+"${OPTIONS[@]}"})"
rule report --root "$OUTROOT" --json "$ROOT/report.json" \
    ${OPTIONS[@]+"${OPTIONS[@]}"} || exit 1
echo "$(date) WINDOW $WINDOW DONE"

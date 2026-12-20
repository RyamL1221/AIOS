"""The extractor test's driver (scripts/run_extractor_test.sh; NeurIPS
Subtask 20c, docs/FULL_GRID.md, "Decided", 3): a paid window opens only
in order and on the user's yes for that window, runs the seven cells on
kernels with the window's extractor, and stops where the rule stops.

The real script runs in the v2 driver test's stub tree. The rule module
(Cerebrum's extractor_test.py, tested there) is a stub that answers with
the exit statuses the test sets.
"""
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.modules.memory import test_bench_v2_driver as v2

ROOT = Path(__file__).resolve().parents[3]
DRIVER = ROOT / "scripts" / "run_extractor_test.sh"

# The AIOS venv's python: the kernel (prints $SIM_KERNEL_LINE), the
# config switcher (its arguments logged), the conflict-copy check.
KERNEL = """#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$2" = pytest ]; then exit "${SIM_STALE_SDK:-0}"; fi
if [ "$1" = -c ]; then exec "$SIM_PYTHON" "$@"; fi  # is the guard loaded?
if [ "$1" = "-m" ]; then
    [ -n "${SIM_KERNEL_LINE:-}" ] && echo "$SIM_KERNEL_LINE"
    exec sleep 600
fi
exit 0
"""

# The Cerebrum venv's python: the rule module, whose ``state`` of a cell
# is what its results file holds, and the harness, which writes
# $SIM_CELL there (default "complete").
HARNESS = """#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$2" = benchmarks.shared_memory.extractor_test ]; then
    case "$3" in
        cost) echo "COST STATEMENT $*"; exit 0 ;;
        gate) exit "${SIM_GATE:-0}" ;;
        window) model=azure_openai/gpt-5.4-nano@2024-10-21
                for word in "$@"; do
                    case "$word" in "$WINDOW"=*) model=${word#*=} ;; esac
                done
                echo "$model 10.0 azure/gpt-5.4-nano" ;;
        state) while [ $# -gt 0 ]; do
                   [ "$1" = --root ] && root=$2
                   [ "$1" = --cell ] && cell=$2
                   shift
               done
               file="$root/$WINDOW/$cell/results_kernel_shared.json"
               if [ -e "$file" ]; then cat "$file"; else echo absent; fi ;;
        cells) echo "v2_mem0 v2 mem0 90 1 -"
               echo "v2_graphiti_v5 v2 graphiti 90 1 profile_agent=V5"
               echo "v1_mem0 v1 mem0 90 1 -" ;;
        absolute) exit "${SIM_ABSOLUTE:-0}" ;;
        report) echo REPORT ;;
    esac
    exit 0
fi
while [ $# -gt 0 ]; do
    [ "$1" = --output ] && out=$2
    shift
done
mkdir -p "$out" && echo "${SIM_CELL:-complete}" > "$out/results_kernel_shared.json"
[ -n "${SIM_EDIT:-}" ] && echo edited >> "$SIM_EDIT"
[ "${SIM_HARNESS_EXIT:-0}" = 4 ] && \\
    echo "STOPPED AT THE CEILING: {\\"unknown_spend\\": ${SIM_UNKNOWN:-false}}"
exit "${SIM_HARNESS_EXIT:-0}"
"""


GUARD = {"AIOS_NETWORK_GUARD": "1",
         "PYTHONPATH": str(ROOT / "tests" / "ci" / "guard")}


# The kernel's /status, and Ollama's version and models.
CURL = """#!/bin/bash
[ -z "${SIM_NO_OLLAMA:-}" ] || case "$*" in *11434*) exit 7 ;; esac
case "$*" in
    */api/version) printf '{"version":"0.40.16"}' ;;
    */api/tags) echo '{"models": [
        {"name": "qwen2.5:7b", "digest": "a"},
        {"name": "other", "digest": "c"},
        {"name": "nomic-embed-text:latest", "digest": "b"}]}' ;;
esac
"""


def launch(tmp_path, **env):
    aios = tmp_path / "AIOS"
    if not aios.exists():
        aios = v2.tree(tmp_path)
        v2.executable(aios / ".venv" / "bin" / "python", KERNEL)
        v2.executable(tmp_path / "Cerebrum" / ".venv" / "bin" / "python",
                      HARNESS)
        v2.executable(tmp_path / "bin" / "curl", CURL)
    time.sleep(1.1)  # each launch's logs get their own names
    calls = tmp_path / "calls.log"
    calls.write_text("")
    clean = {k: v for k, v in os.environ.items() if k not in (
        "EXTRACTOR_SPEND_APPROVED", "DRY_RUN", "EXTRACTORS", "USERS",
        "CEILING", "AIOS_NETWORK_GUARD", "KERNEL_SESSIONS", "RERUN",
        "PYTHONPATH", "OUTROOT")}
    launch.count = getattr(launch, "count", 0) + 1
    done = subprocess.run(
        ["bash", str(DRIVER)], cwd=aios, capture_output=True, text=True,
        timeout=120, env={
            **clean, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "CALLS": str(calls), "WINDOW": "nano",
            "SIM_PYTHON": sys.executable,
            "RUN_PREFIX": f"t{launch.count}", **env})
    assert (aios / "aios" / "config" / "config.yaml").read_text() == \
        "memory: {}\n"
    return done, calls.read_text().splitlines()


def harness_calls(calls):
    return [c for c in calls if "run_evaluation" in c]


def kernels(calls):
    return [c for c in calls if "uvicorn" in c]


def window_dir(tmp_path, window="nano"):
    return (tmp_path / "Cerebrum" / "results" / "extractor_s20c" / window)


@pytest.mark.parametrize("approved", [None, "mini", "1", "yes", "nano:",
                                      "nano:all", "nano:-5", "mini:10"])
def test_no_call_is_made_without_the_users_yes_for_this_window(tmp_path,
                                                               approved):
    """The statement is printed and the driver stops; a yes for another
    window, or one that names none, is not a yes for this one."""
    done, calls = launch(tmp_path, **(
        {"EXTRACTOR_SPEND_APPROVED": approved} if approved else {}))
    assert done.returncode == 3, done.stdout + done.stderr
    assert "COST STATEMENT" in done.stdout
    assert "--window nano" in done.stdout
    assert "NOT APPROVED" in done.stdout
    assert not harness_calls(calls) and not kernels(calls)


def test_a_window_out_of_order_is_refused_whatever_was_approved(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_GATE="6")
    assert done.returncode == 6
    assert not harness_calls(calls) and not kernels(calls)


def test_the_approved_window_runs_every_cell(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0, done.stdout + done.stderr
    ran = harness_calls(calls)
    assert len(ran) == len(kernels(calls)) == 3
    for call in ran:
        for flag in ("--first-user 90", "--method kernel_shared",
                     "--extractor azure_openai/gpt-5.4-nano@2024-10-21",
                     "--no-judge",
                     "--backend-ceiling 10.0", "--kernel-sessions on",
                     "--assistant-model qwen2.5:7b:ollama"):
            assert flag in call, (flag, call)
    # One ledger for the window's cells.
    assert len({c.split("--backend-ledger ")[1].split()[0]
                for c in ran}) == 1
    assert ["--variants profile_agent=V5" in c for c in ran] == [
        False, True, False]
    assert ["--dataset users_v2" in c for c in ran] == [True, True, False]


def test_each_cells_kernel_has_its_benchmarks_settings(tmp_path):
    """v2's are Amendment 6's and 4's; v1's are the pilots', whatever
    the cell before left in the config."""
    _, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    modes = [c for c in calls if "set_memory_mode.py" in c]
    v2_mode = ("--kernel-memory on --extract off --recency session "
               "--barrier-timeout-ms 60000 --k 30 --budget 300 "
               "--supersession exclude --write-quota off --ablate none "
               "--backend-llm azure_openai/gpt-5.4-nano@2024-10-21")
    v1_mode = ("--kernel-memory on --extract on --recency off "
               "--barrier-timeout-ms 60000 --k 10 --budget 2000 "
               "--supersession off --write-quota off --ablate none "
               "--backend-llm azure_openai/gpt-5.4-nano@2024-10-21")
    assert [m.split("--provider ")[1] for m in modes] == [
        f"mem0 {v2_mode}", f"graphiti {v2_mode}", f"mem0 {v1_mode}"]


@pytest.mark.parametrize("window, status, code, ran", [
    ("nano", "5", 5, 1), ("mini", "5", 5, 1),
    # gpt-4o's own break is reported, and its cells are still needed.
    ("reference", "5", 0, 3),
    ("nano", "7", 7, 1), ("reference", "7", 7, 1)])
def test_the_window_ends_where_the_rule_says(tmp_path, window, status, code,
                                             ran):
    done, calls = launch(tmp_path, WINDOW=window, SIM_ABSOLUTE=status,
                         EXTRACTOR_SPEND_APPROVED=window)
    assert done.returncode == code, done.stdout
    assert len(harness_calls(calls)) == ran


def test_a_stale_sdk_copy_is_refused_before_any_call(tmp_path):
    """The kernel would record no served model: a paid cell nobody can
    read (the dry run's first attempt)."""
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_STALE_SDK="1")
    assert done.returncode == 1 and "stale" in done.stderr
    assert not harness_calls(calls) and not kernels(calls)


def test_the_ceiling_stops_the_window(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_HARNESS_EXIT="4", SIM_CELL="1 of 60 users ran")
    assert done.returncode == 4 and "stop and ask" in done.stdout
    assert len(harness_calls(calls)) == 1
    # The same yes does not go on, nor does one for no more.
    for approved in ("nano", "nano:10"):
        done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED=approved)
        assert done.returncode == 4 and "ask the user" in done.stdout
        assert "RERUN=<cell>" in done.stdout
        assert not harness_calls(calls)
    # The cell the ceiling cut is bought again whole: named, too.
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano:15")
    assert done.returncode == 7 and not harness_calls(calls)
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano:15",
                         RERUN="v2_mem0")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "--ceiling 15" in done.stdout
    assert all("--backend-ceiling 15 " in c for c in harness_calls(calls))


def test_a_cell_stopped_at_a_failed_trial_is_read_then_looked_at(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_HARNESS_EXIT="5", SIM_CELL="failed trials: 90")
    assert done.returncode == 7
    assert "UNREADABLE v2_mem0: failed trials: 90" in done.stdout
    assert [c for c in calls if "extractor_test absolute" in c]
    assert len(harness_calls(calls)) == 1


def test_a_second_draw_is_the_users_word(tmp_path):
    """A relaunch never runs again a cell that has results."""
    launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
           SIM_CELL="failed trials: 90")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 7 and "RERUN=v2_mem0" in done.stdout
    assert not harness_calls(calls)
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         RERUN="v2_mem0")
    assert done.returncode == 0 and len(harness_calls(calls)) == 3
    (aside,) = (window_dir(tmp_path) / "set_aside").glob("v2_mem0_*")
    assert "failed trials" in (
        aside / "results_kernel_shared.json").read_text()


def test_a_run_prefix_is_used_once(tmp_path):
    """Under an old prefix the store's tombstones would hide a forget
    that does not work (known issue 36)."""
    launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano", RUN_PREFIX="same",
           SIM_HARNESS_EXIT="1")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         RUN_PREFIX="same")
    assert done.returncode == 1 and "used by an earlier" in done.stderr
    assert not harness_calls(calls)


def test_the_ledgers_directory_is_fixed(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         OUTROOT="results/other")
    assert done.returncode == 1 and "start the ledger anew" in done.stderr
    assert not harness_calls(calls)


def test_the_test_runs_in_kernel_sessions_only(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         KERNEL_SESSIONS="off")
    assert done.returncode == 1 and not harness_calls(calls)


def real_git(tmp_path):
    """The stub checkouts as real repositories, with a document and a
    file the cells run on in each."""
    if not (tmp_path / "AIOS").exists():
        launch(tmp_path)  # builds the tree; not approved, nothing runs
    (tmp_path / "bin" / "git").unlink()
    for repo, code in ((tmp_path / "Cerebrum", "cerebrum/a.py"),
                       (tmp_path / "AIOS", "runtime/a.py")):
        for name in (code, "docs/status.md"):
            (repo / name).parent.mkdir(parents=True, exist_ok=True)
            (repo / name).write_text("1\n")
        (repo / ".gitignore").write_text(
            "results\n.venv\n.env\naios/config/config.yaml\n")
        commit(repo, "init", "-q")
        commit(repo)


def commit(repo, *command):
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c",
           "user.email=t@t.example"]
    for args in ([list(command)] if command else
                 [["add", "-A"], ["commit", "-qm", "c"]]):
        subprocess.run(git + args, check=True, capture_output=True)


@pytest.mark.parametrize("repo, name, code", [
    ("AIOS", "docs/status.md", 0), ("Cerebrum", "docs/status.md", 0),
    ("AIOS", "runtime/a.py", 1), ("Cerebrum", "cerebrum/a.py", 1)])
def test_only_changed_code_refuses_a_launch(tmp_path, repo, name, code):
    """Cells of two code versions are not comparable; a committed
    document is no change. Either way no finished cell is bought twice.
    With real git."""
    real_git(tmp_path)
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0, done.stdout + done.stderr
    (tmp_path / repo / name).write_text("2\n")
    commit(tmp_path / repo)
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == code, done.stdout + done.stderr
    assert ("the code changed" in done.stderr) is bool(code)
    assert not harness_calls(calls)


def test_a_document_edited_during_a_run_locks_nothing(tmp_path):
    """The status file is written while a window runs: its cells stay,
    and the next launch goes on once it is committed."""
    real_git(tmp_path)
    notes = tmp_path / "AIOS" / "docs" / "status.md"
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                     SIM_EDIT=str(notes))
    assert done.returncode == 0, done.stdout + done.stderr
    commit(tmp_path / "AIOS")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0, done.stdout + done.stderr
    assert not harness_calls(calls)


def test_code_edited_during_a_run_ends_it_at_that_cell(tmp_path):
    real_git(tmp_path)
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_EDIT=str(tmp_path / "Cerebrum" / "cerebrum"
                                      / "a.py"))
    assert done.returncode == 1 and "CODE CHANGED" in done.stdout
    assert len(harness_calls(calls)) == 1
    assert not (window_dir(tmp_path) / "v2_mem0"
                / "results_kernel_shared.json").exists()


def test_code_may_be_fixed_after_a_cell_nobody_read(tmp_path):
    """Azure refuses the first request, the request's code is fixed: no
    cell was read, so nothing is incomparable."""
    real_git(tmp_path)
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                     SIM_KERNEL_LINE="litellm.BadRequestError: 400")
    assert done.returncode == 8
    (tmp_path / "Cerebrum" / "cerebrum" / "a.py").write_text("fixed\n")
    commit(tmp_path / "Cerebrum")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         RERUN="v2_mem0")
    assert done.returncode == 0, done.stdout + done.stderr
    assert len(harness_calls(calls)) == 3


def test_a_silent_model_server_is_refused_not_frozen(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_NO_OLLAMA="1")
    assert done.returncode == 1 and "does not answer" in done.stderr
    assert not harness_calls(calls)
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (window_dir(tmp_path).parent / "model_server").read_text() == (
        '{"version":"0.40.16"}\nnomic-embed-text:latest b\nqwen2.5:7b a\n')


@pytest.mark.parametrize("what", ["config_sha256", "model_server"])
def test_a_changed_config_or_model_server_is_refused(tmp_path, what):
    """Neither is in git, and either makes new cells incomparable: seen
    before a window is paid for, not after."""
    launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    frozen = window_dir(tmp_path).parent / what
    assert frozen.exists()
    frozen.write_text("another\n")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="reference",
                         WINDOW="reference")
    assert done.returncode == 1 and f"{what} changed" in done.stderr
    assert not harness_calls(calls)


def test_an_unknown_spend_is_not_the_ceiling(tmp_path):
    """It is found out and written into the ledger; no higher ceiling is
    asked for."""
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                     SIM_HARNESS_EXIT="4", SIM_UNKNOWN="true")
    assert done.returncode == 4 and "UNKNOWN SPEND" in done.stdout
    assert not (window_dir(tmp_path) / "stopped_at_ceiling").exists()


def test_a_broken_line_outranks_the_ceiling(tmp_path):
    """A cell cut at the ceiling that broke a line has failed: there is
    nothing to ask more money for."""
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                     SIM_HARNESS_EXIT="4", SIM_ABSOLUTE="5")
    assert done.returncode == 5


def test_a_failed_harness_stops_the_window(tmp_path):
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_HARNESS_EXIT="1")
    assert done.returncode == 1 and "FAILED v2_mem0" in done.stdout
    assert len(harness_calls(calls)) == 1


@pytest.mark.parametrize("line", [
    "litellm.RateLimitError: 429", "Error code: 400 - {'error': ...}",
    "litellm.Timeout: the read timed out",
    # Azure's 403 (the firewall) and 500, and its 502.
    "litellm.APIError: AzureException APIError - Forbidden",
    "litellm.BadGatewayError: BadGatewayError", "BadGatewayError",
    "litellm.APIConnectionError: Connection reset"])
def test_a_cell_with_provider_errors_is_set_aside_not_read(tmp_path, line):
    """A call Azure refused or dropped lost a write the model never
    saw."""
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_KERNEL_LINE=line)
    assert done.returncode == 8, done.stdout
    assert not [c for c in calls if "extractor_test absolute" in c]
    window = window_dir(tmp_path)
    assert not (window / "v2_mem0"
                / "results_kernel_shared.json").exists()
    assert len(list((window / "set_aside").glob("v2_mem0_*"))) == 1
    # It is not drawn again by a plain relaunch.
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 7 and "RERUN=v2_mem0" in done.stdout
    assert not harness_calls(calls)
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         RERUN="v2_mem0")
    assert done.returncode == 0 and len(harness_calls(calls)) == 3


def test_a_resume_runs_only_the_cells_without_results(tmp_path):
    launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    window = window_dir(tmp_path)
    (window / "v1_mem0" / "results_kernel_shared.json").unlink()
    (window / "v1_mem0" / "part").write_text("part")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0
    (ran,) = harness_calls(calls)
    assert "users_v1" in ran
    (aside,) = (window / "set_aside").glob("v1_mem0_*")
    assert (aside / "part").read_text() == "part"


@pytest.mark.parametrize("env, why", [
    ({"DRY_RUN": "1", "OUTROOT": "results/dry", "EXTRACTORS": "nano=ollama/s"}, "network guard"),
    # The variable alone loads nothing.
    ({"DRY_RUN": "1", "OUTROOT": "results/dry", "AIOS_NETWORK_GUARD": "1",
      "EXTRACTORS": "nano=ollama/s"}, "network guard"),
    ({"DRY_RUN": "1", "OUTROOT": "results/dry", **GUARD, "EXTRACTORS": "nano=azure_openai/gpt-4o"},
     "not a local model"),
    # Another window's stub does not stand for this one's model.
    ({"DRY_RUN": "1", "OUTROOT": "results/dry", **GUARD, "EXTRACTORS": "mini=ollama/s"},
     "nano's model is azure_openai/gpt-5.4-nano"),
    ({"EXTRACTORS": "nano=ollama/s"}, "DRY_RUN's only"),
    ({"CEILING": "500"}, "DRY_RUN's only"),
    ({"WINDOW": "all"}, "nano, mini or reference")])
def test_the_dry_runs_way_past_the_approval_reaches_no_paid_model(
        tmp_path, env, why):
    done, calls = launch(tmp_path, **env)
    assert done.returncode == 1 and why in done.stderr
    assert not harness_calls(calls)


def test_the_dry_run_cannot_write_into_the_tests_results(tmp_path):
    done, calls = launch(tmp_path, DRY_RUN="1", **GUARD,
                         EXTRACTORS="nano=ollama/stub-nano")
    assert done.returncode == 1 and "OUTROOT of its own" in done.stderr
    assert not harness_calls(calls)


def test_the_dry_run_passes_its_models_on(tmp_path):
    done, calls = launch(
        tmp_path, OUTROOT="results/dry", DRY_RUN="1", **GUARD, USERS="1",
        EXTRACTORS="nano=ollama/stub-nano mini=ollama/stub-mini",
        CEILING="0.5")
    assert done.returncode == 0, done.stdout + done.stderr
    rule = [c for c in calls if "extractor_test" in c
            and "extractor_test cost" not in c]
    assert all("--extractor nano=ollama/stub-nano --extractor "
               "mini=ollama/stub-mini --users 1" in c for c in rule)
    assert all("--backend-ceiling 0.5" in c for c in harness_calls(calls))
    assert all("--loop asyncio" in c for c in kernels(calls))


def test_a_recorded_commit_the_clone_lacks_is_said_so(tmp_path):
    """Subtask 23c: git exits 128 for a recorded commit it cannot find
    (a clone after the history rewrite of 2026-12-16): that is no
    "the code changed", and the driver stops saying so."""
    real_git(tmp_path)
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0, done.stdout + done.stderr
    (ran_at,) = tmp_path.rglob("ran_at")
    harness, kernel = ran_at.read_text().split()[:2]
    ran_at.write_text(f"{harness} e24a9de{'0' * 33}\n")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "COMMIT_MAP" in done.stderr
    assert "the code changed" not in done.stderr
    assert not harness_calls(calls)


def failing_git(tmp_path, revision):
    """``git`` that exits 128 on ``diff --quiet REV`` for a REV matching
    the bash pattern ``revision``; every other call is the real git."""
    import shutil
    real = shutil.which("git")
    stub = tmp_path / "bin" / "git"
    stub.write_text(f"""#!/bin/bash
args=("$@")
for i in "${{!args[@]}}"; do
    if [ "${{args[$i]}}" = diff ] && [ "${{args[$((i + 1))]}}" = --quiet ] \\
            && [[ "${{args[$((i + 2))]}}" =~ {revision} ]]; then
        echo "fatal: stubbed failure" >&2; exit 128
    fi
done
exec {real} "$@"
""")
    stub.chmod(0o755)


def test_git_failing_at_the_start_is_not_changed_code(tmp_path):
    """Subtask 23c: git diff exiting 128 on a recorded commit stops the
    launch with git's reason, not "the code changed"."""
    real_git(tmp_path)
    done, _ = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0, done.stdout + done.stderr
    failing_git(tmp_path, "^[0-9a-f]{40}$")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "git diff in" in done.stderr
    assert "the code changed" not in done.stderr
    assert not harness_calls(calls)


def test_git_failing_after_a_cell_sets_it_aside(tmp_path):
    """Subtask 23c's verify pass: a cell whose code could not be compared
    after it ran is set aside and marked, never left to be read."""
    real_git(tmp_path)
    failing_git(tmp_path, "^[0-9a-f]{40}$")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "CODE NOT COMPARED" in done.stdout
    assert "CODE CHANGED" not in done.stdout
    assert len(harness_calls(calls)) == 1
    window = window_dir(tmp_path)
    (aside,) = (window / "set_aside").glob("*")
    assert list(window.glob("*/not_again"))


def test_git_failing_on_the_tree_is_not_tracked_changes(tmp_path):
    """The launch's own check of the working tree says git's error."""
    real_git(tmp_path)
    failing_git(tmp_path, "^HEAD$")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 1, done.stdout + done.stderr
    assert "git diff in" in done.stderr
    assert "tracked changes" not in done.stderr
    assert not harness_calls(calls)

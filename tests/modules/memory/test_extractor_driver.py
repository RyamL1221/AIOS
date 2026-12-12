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
if [ "$1" = "-m" ]; then
    [ -n "${SIM_KERNEL_LINE:-}" ] && echo "$SIM_KERNEL_LINE"
    exec sleep 600
fi
exit 0
"""

# The Cerebrum venv's python: the rule module, and the harness, which
# writes its cell unless $SIM_HARNESS_EXIT says otherwise.
HARNESS = """#!/bin/bash
echo "$*" >> "$CALLS"
if [ "$2" = benchmarks.shared_memory.extractor_test ]; then
    case "$3" in
        cost) echo "COST STATEMENT $5"; exit 0 ;;
        gate) exit "${SIM_GATE:-0}" ;;
        window) echo "azure_openai/gpt-5.4-nano 10.0 azure/gpt-5.4-nano" ;;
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
mkdir -p "$out" && echo "${SIM_CELL:-done}" > "$out/results_kernel_shared.json"
[ "${SIM_HARNESS_EXIT:-0}" = 4 ] && echo "STOPPED AT THE CEILING: {}"
exit "${SIM_HARNESS_EXIT:-0}"
"""


def launch(tmp_path, **env):
    aios = tmp_path / "AIOS"
    if not aios.exists():
        aios = v2.tree(tmp_path)
        v2.executable(aios / ".venv" / "bin" / "python", KERNEL)
        v2.executable(tmp_path / "Cerebrum" / ".venv" / "bin" / "python",
                      HARNESS)
    time.sleep(1.1)  # each launch's logs get their own names
    calls = tmp_path / "calls.log"
    calls.write_text("")
    clean = {k: v for k, v in os.environ.items() if k not in (
        "EXTRACTOR_SPEND_APPROVED", "DRY_RUN", "EXTRACTORS", "USERS",
        "CEILING", "AIOS_NETWORK_GUARD")}
    done = subprocess.run(
        ["bash", str(DRIVER)], cwd=aios, capture_output=True, text=True,
        timeout=120, env={
            **clean, "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
            "CALLS": str(calls), "WINDOW": "nano", "RUN_PREFIX": "t1",
            "OUTROOT": "results/x", **env})
    assert (aios / "aios" / "config" / "config.yaml").read_text() == \
        "memory: {}\n"
    return done, calls.read_text().splitlines()


def harness_calls(calls):
    return [c for c in calls if "run_evaluation" in c]


def kernels(calls):
    return [c for c in calls if "uvicorn" in c]


@pytest.mark.parametrize("approved", [None, "mini", "1", "yes"])
def test_no_call_is_made_without_the_users_yes_for_this_window(tmp_path,
                                                               approved):
    """The statement is printed and the driver stops; a yes for another
    window, or one that names none, is not a yes for this one."""
    done, calls = launch(tmp_path, **(
        {"EXTRACTOR_SPEND_APPROVED": approved} if approved else {}))
    assert done.returncode == 3, done.stdout + done.stderr
    assert "COST STATEMENT nano" in done.stdout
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
                     "--extractor azure_openai/gpt-5.4-nano", "--no-judge",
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
               "--backend-llm azure_openai/gpt-5.4-nano")
    v1_mode = ("--kernel-memory on --extract on --recency off "
               "--barrier-timeout-ms 60000 --k 10 --budget 2000 "
               "--supersession off --write-quota off --ablate none "
               "--backend-llm azure_openai/gpt-5.4-nano")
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
                         SIM_HARNESS_EXIT="4")
    assert done.returncode == 4 and "stop and ask" in done.stdout
    assert len(harness_calls(calls)) == 1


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


def test_a_rate_limited_cell_is_set_aside_not_read(tmp_path):
    """A call Azure refused for its rate lost a write the model never
    saw."""
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano",
                         SIM_KERNEL_LINE="litellm.RateLimitError: 429")
    assert done.returncode == 8, done.stdout
    assert not [c for c in calls if "extractor_test absolute" in c]
    window = tmp_path / "Cerebrum" / "results" / "x" / "nano"
    assert not (window / "v2_mem0").exists()
    assert len(list((window / "set_aside").glob("v2_mem0_*"))) == 1


def test_a_resume_runs_only_the_unfinished_cells(tmp_path):
    launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    window = tmp_path / "Cerebrum" / "results" / "x" / "nano"
    (window / "v1_mem0" / "results_kernel_shared.json").write_text("part")
    done, calls = launch(tmp_path, EXTRACTOR_SPEND_APPROVED="nano")
    assert done.returncode == 0
    (ran,) = harness_calls(calls)
    assert "users_v1" in ran
    (aside,) = (window / "set_aside").glob("v1_mem0_*")
    assert (aside / "results_kernel_shared.json").read_text() == "part"


@pytest.mark.parametrize("env, why", [
    ({"DRY_RUN": "1", "EXTRACTORS": "nano=ollama/s"},
     "AIOS_NETWORK_GUARD"),
    ({"DRY_RUN": "1", "AIOS_NETWORK_GUARD": "1",
      "EXTRACTORS": "nano=azure_openai/gpt-4o"}, "not a local model"),
    ({"EXTRACTORS": "nano=ollama/s"}, "DRY_RUN's only"),
    ({"CEILING": "500"}, "DRY_RUN's only"),
    ({"WINDOW": "all"}, "nano, mini or reference")])
def test_the_dry_runs_way_past_the_approval_reaches_no_paid_model(
        tmp_path, env, why):
    done, calls = launch(tmp_path, **env)
    assert done.returncode == 1 and why in done.stderr
    assert not harness_calls(calls)


def test_the_dry_run_passes_its_models_on(tmp_path):
    done, calls = launch(
        tmp_path, DRY_RUN="1", AIOS_NETWORK_GUARD="1", USERS="1",
        EXTRACTORS="nano=ollama/stub-nano mini=ollama/stub-mini",
        CEILING="0.5")
    assert done.returncode == 0, done.stdout + done.stderr
    rule = [c for c in calls if "extractor_test" in c
            and "extractor_test cost" not in c]
    assert all("--extractor nano=ollama/stub-nano --extractor "
               "mini=ollama/stub-mini --users 1" in c for c in rule)
    assert all("--backend-ceiling 0.5" in c for c in harness_calls(calls))
    assert all("--loop asyncio" in c for c in kernels(calls))

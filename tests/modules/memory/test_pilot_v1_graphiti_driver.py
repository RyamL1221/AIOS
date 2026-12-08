"""The pilot_v1 Graphiti driver (scripts/run_pilot_v1_graphiti.sh;
NeurIPS Subtask 16).

The kernel stores a v1 chat turn after the reply, in the background, and
``GET /memory/cost`` waits on the user's write barrier for it. A Graphiti
turn takes longer than the config's 5 s barrier timeout, so the driver
sets 60 s, as the benchmark v2 driver does: at 5 s, 7 of the first 12
cost reads of the smoke's first launch timed out and missed calls.

The real script runs in the v2 driver test's stub tree, with a
``set_memory_mode.py`` stub that records its arguments.
"""
import os
import subprocess
from pathlib import Path

import pytest

from tests.modules.memory import test_bench_v2_driver as v2

DRIVER = (Path(__file__).resolve().parents[3] / "scripts"
          / "run_pilot_v1_graphiti.sh")
# The A-MEM pilot's driver (Subtask 17): this one with BACKEND=amem.
AMEM_DRIVER = DRIVER.parent / "run_pilot_v1_amem.sh"

# The AIOS venv's python: as the kernel, waits to be stopped; as
# set_memory_mode.py, records its arguments; as archive_artifacts.py,
# runs the real script.
RECORDING = """#!/bin/bash
case "$1" in  # the conflict-copy pre-flight (Subtask 20b): no copies
    */check_conflict_copies.py) exit 0 ;;
esac
if [ "$1" = "scripts/archive_artifacts.py" ]; then
    shift; exec "$SIM_PYTHON" "$SIM_ARCHIVE" "$@"
fi
if [ "$1" = "-m" ] && [ "$2" = "uvicorn" ]; then
    exec sleep 600
fi
echo "$*" >> "$MODE_LOG"
exit 0
"""


def test_every_phase_sets_the_barrier_timeout(tmp_path):
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    modes = tmp_path / "modes.log"
    env = {**os.environ,
           "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "MODELS": "qwen", "TRIALS": "1", "LEVELS": "0",
           "RUN_PREFIX": "t1", "OUTROOT": "results/sim",
           "MODE_LOG": str(modes)}
    result = subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    calls = modes.read_text().splitlines()
    assert [c for c in calls if "--kernel-memory on" in c]
    assert [c for c in calls if "--kernel-memory off" in c]
    assert all("--barrier-timeout-ms 60000" in c for c in calls), calls


def test_methods_runs_only_the_named_cells(tmp_path):
    """``METHODS`` runs only the methods it names (Subtask 17's Decision
    2 re-ran native Graphiti alone, at H = 0 and 2)."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    env = {**os.environ,
           "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "MODELS": "qwen", "TRIALS": "1", "PHASES": "agent_gra",
           "METHODS": "native_graphiti", "RUN_PREFIX": "t1",
           "OUTROOT": "results/sim",
           "MODE_LOG": str(tmp_path / "modes.log")}
    result = subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    root = tmp_path / "Cerebrum" / "results" / "sim" / "qwen"
    cells = sorted(f"{phase.name}/{cell.name}"
                   for phase in root.iterdir() if phase.name != "logs"
                   for cell in phase.iterdir())
    assert cells == ["agent_gra/h0_native_graphiti",
                     "agent_gra/h2_native_graphiti"]


@pytest.mark.parametrize("driver, backend", [
    (DRIVER, {"BACKEND": "amem"}),
    # The A-MEM pilot ran through the wrapper, which sets BACKEND itself.
    (AMEM_DRIVER, {}),
], ids=["backend_amem", "amem_driver"])
def test_backend_amem_runs_the_amem_cells(tmp_path, driver, backend):
    """``BACKEND=amem`` (scripts/run_pilot_v1_amem.sh; Subtask 17) runs
    the pilot on an A-MEM kernel: kernel_shared in ``kamem``, the
    replicated and native A-MEM methods in ``agent_amem``."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    modes = tmp_path / "modes.log"
    env = {**{k: v for k, v in os.environ.items() if k != "BACKEND"},
           "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "MODELS": "qwen", "TRIALS": "1", "LEVELS": "0",
           "RUN_PREFIX": "t1", "OUTROOT": "results/sim",
           "MODE_LOG": str(modes), **backend}
    result = subprocess.run(["bash", str(driver)], cwd=aios, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    root = tmp_path / "Cerebrum" / "results" / "sim" / "qwen"
    cells = sorted(f"{phase.name}/{cell.name}"
                   for phase in root.iterdir() if phase.name != "logs"
                   for cell in phase.iterdir())
    assert cells == ["agent_amem/h0_native_amem",
                     "agent_amem/h0_replicated_amem",
                     "kamem/h0_kernel_shared"]
    calls = modes.read_text().splitlines()
    assert all("--provider amem" in c for c in calls), calls
    assert "kernel_memory_ops=0" in result.stdout


def test_archive_copies_a_clean_runs_outroot(tmp_path):
    """``ARCHIVE`` (Subtask 17) on a clean run: the run's OUTROOT, its
    results as well as its logs, with SHA256SUMS."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    env = {**os.environ,
           "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "MODELS": "qwen", "TRIALS": "1", "LEVELS": "0",
           "PHASES": "agent_gra", "RUN_PREFIX": "t1",
           "OUTROOT": "results/sim", "MODE_LOG": str(tmp_path / "m.log"),
           **v2.archiving(tmp_path)}
    result = subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "none holds a key value; copied to" in result.stdout
    copied = tmp_path / "artifacts" / "run1"
    assert [p.name for p in (copied / "logs").glob("kernel_qwen_agent_gra_*")]
    cell = (copied / "qwen" / "agent_gra" / "h0_replicated_graphiti"
            / "results_replicated_graphiti.json")
    assert cell.is_file()
    sums = (copied / "SHA256SUMS").read_text()
    assert ("./qwen/agent_gra/h0_replicated_graphiti/"
            "results_replicated_graphiti.json") in sums


def test_archive_refuses_a_log_holding_a_key(tmp_path):
    """``ARCHIVE`` (Subtask 17): a cell's log holds a configured key, so
    the driver fails and copies nothing."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    env = {**os.environ,
           "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "MODELS": "qwen", "TRIALS": "1", "LEVELS": "0",
           "PHASES": "agent_gra", "RUN_PREFIX": "t1",
           "OUTROOT": "results/sim", "MODE_LOG": str(tmp_path / "m.log"),
           **v2.archiving(tmp_path, SIM_HARNESS_LINE=f"api_key={v2.KEY}")}
    result = subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 1, result.stdout + result.stderr
    assert "ARCHIVE REFUSED" in result.stdout
    assert v2.KEY not in result.stdout + result.stderr
    assert not (tmp_path / "artifacts" / "run1").exists()


def _run(tmp_path, aios, **extra):
    env = {**{k: v for k, v in os.environ.items()
              if k not in ("BACKEND", "JUDGE", "TAG")},
           "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "MODELS": "qwen", "TRIALS": "1", "RUN_PREFIX": "t1",
           "OUTROOT": "results/sim",
           "MODE_LOG": str(tmp_path / "modes.log"),
           "SIM_ARGS_LOG": str(tmp_path / "args.log"), **extra}
    return subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                          capture_output=True, text=True, timeout=120)


def _cells(tmp_path):
    root = tmp_path / "Cerebrum" / "results" / "sim" / "qwen"
    return sorted(f"{phase.name}/{cell.name}"
                  for phase in root.iterdir() if phase.name != "logs"
                  for cell in phase.iterdir())


def test_backend_inhouse_runs_the_inhouse_cells(tmp_path):
    """``BACKEND=inhouse`` (Subtask 22: the H = 2 pair before and after
    the library move, and the AIOS reference cells) runs kernel_shared
    on an in-house kernel and the replicated and native in-house
    methods on an in-house kernel with memory off."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    result = _run(tmp_path, aios, BACKEND="inhouse", LEVELS="2")
    assert result.returncode == 0, result.stdout + result.stderr
    assert _cells(tmp_path) == ["agent_inh/h2_native_inhouse",
                                "agent_inh/h2_replicated_inhouse",
                                "kinh/h2_kernel_shared"]
    calls = (tmp_path / "modes.log").read_text().splitlines()
    assert calls and all("--provider in-house" in c for c in calls), calls
    assert "kernel_memory_ops=0" in result.stdout


def test_judge_none_runs_the_cells_without_the_judge(tmp_path):
    """``JUDGE=none`` passes ``--no-judge`` and no judge model."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    result = _run(tmp_path, aios, BACKEND="inhouse", LEVELS="0",
                  JUDGE="none", METHODS="kernel_shared")
    assert result.returncode == 0, result.stdout + result.stderr
    args = (tmp_path / "args.log").read_text().splitlines()
    assert args and all("--no-judge" in a for a in args), args
    assert not any("--judge-model" in a for a in args), args


def test_the_default_judge_is_still_the_greedy_judge(tmp_path):
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    result = _run(tmp_path, aios, BACKEND="inhouse", LEVELS="0",
                  METHODS="kernel_shared")
    assert result.returncode == 0, result.stdout + result.stderr
    args = (tmp_path / "args.log").read_text().splitlines()
    assert args and all("--judge-model gpt-5.4:azure" in a
                        for a in args), args


# A git whose tag and HEAD differ: HEAD is $SIM_HEAD, the tag $SIM_TAG.
TAGGED_GIT = """#!/bin/bash
case "$*" in
    *rev-parse*HEAD*) echo "$SIM_HEAD" ;;
    *rev-parse*) echo "$SIM_TAG" ;;
esac
exit 0
"""


@pytest.mark.parametrize("head, code", [("aaa111", 0), ("bbb222", 1)],
                         ids=["at_tag", "not_at_tag"])
def test_tag_requires_both_heads_at_the_tag(tmp_path, head, code):
    """``TAG`` (Subtask 22's frozen ``neurips-subtask-22-code``): the
    driver runs only when both repos' HEAD is the tag's commit."""
    aios = v2.tree(tmp_path)
    v2.executable(aios / ".venv" / "bin" / "python", RECORDING)
    v2.executable(tmp_path / "bin" / "git", TAGGED_GIT)
    result = _run(tmp_path, aios, BACKEND="inhouse", LEVELS="0",
                  METHODS="kernel_shared", TAG="t22",
                  SIM_HEAD=head, SIM_TAG="aaa111")
    assert result.returncode == code, result.stdout + result.stderr
    if code:
        assert "is not at t22" in result.stderr
        assert not (tmp_path / "args.log").exists()

"""Subtask 22's step 4 driver (scripts/run_second_runtime.sh), run in a
stub tree: the frozen tag, no kernel during a LangGraph cell, the
sandbox, the cells and their order, the functional check's verdict, the
AIOS reference cells and the one-server check."""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.modules.memory import test_bench_v2_driver as v2

ROOT = Path(__file__).resolve().parents[3]
DRIVER = ROOT / "scripts" / "run_second_runtime.sh"

# The Cerebrum venv's python: the harness writes a results file with the
# server and digests of $SIM_VERSION; the analysis writes its report
# ($SIM_FC is the functional check's word); a script on stdin runs.
HARNESS = """#!/bin/bash
[ "$1" = "-" ] && exec python3 "$@"
echo "$*" >> "$SIM_ARGS_LOG"
echo "store=$CEREBRUM_LANGGRAPH_MEMORY_DIR" >> "$SIM_ARGS_LOG"
case "$*" in *"--method ${SIM_FAIL_METHOD:-none} "*)
    [ -e "$SIM_FAIL_ONCE" ] || { touch "$SIM_FAIL_ONCE"; exit 1; } ;;
esac
if [ "$2" = "benchmarks.shared_memory.second_runtime" ]; then
    while [ $# -gt 0 ]; do
        [ "$1" = "--markdown" ] && md=$2
        shift
    done
    echo "- FC1: ${SIM_FC:-PASS}" > "$md"
    exit 0
fi
while [ $# -gt 0 ]; do
    case $1 in
        --method) method=$2; shift ;;
        --output) out=$2; shift ;;
    esac
    shift
done
mkdir -p "$out"
version=${SIM_VERSION:-0.40.16}
case "$out" in */aios/*) version=${SIM_AIOS_VERSION:-$version} ;; esac
printf '{"experiment_metadata": {"local_models": {"ollama_version": "%s", "models": {"ollama/qwen2.5:7b": {"roles": ["assistant"], "digest": "d1"}}}}}' "$version" > "$out/results_$method.json"
"""
CELL_DONE = """import sys
from pathlib import Path
sys.exit(0 if Path(sys.argv[1]).is_file() else 1)
"""


def tree(tmp_path: Path, sandbox=True, port_used=False) -> Path:
    aios = v2.tree(tmp_path)
    (aios / "scripts" / "pilot_cell_done.py").write_text(CELL_DONE)
    v2.executable(tmp_path / "Cerebrum" / ".venv" / "bin" / "python",
                  HARNESS)
    shutil.copy(ROOT / "scripts" / "run_pilot_v1_graphiti.sh",
                aios / "scripts")
    if sandbox:
        v2.executable(tmp_path / "bin" / "sandbox-exec", "#!/bin/bash\n")
    if port_used:
        v2.executable(tmp_path / "bin" / "lsof", "#!/bin/bash\nexit 0\n")
    return aios


def run(tmp_path, aios, **extra):
    path = f"{tmp_path / 'bin'}:/usr/bin:/bin"
    env = {"PATH": path, "HOME": str(tmp_path), "TAG": "t22",
           "RUN_PREFIX": "r1", "OUTROOT": "results/s22",
           "SIM_ARGS_LOG": str(tmp_path / "args.log"),
           "MODE_LOG": str(tmp_path / "modes.log"), **extra}
    return subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                          capture_output=True, text=True, timeout=120)


def harness_calls(tmp_path):
    path = tmp_path / "args.log"
    return path.read_text().splitlines() if path.exists() else []


def test_the_functional_check_runs_the_six_cells_and_its_verdict(tmp_path):
    aios = tree(tmp_path)
    done = run(tmp_path, aios, STAGE="functional")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "FUNCTIONAL CHECK PASSED" in done.stdout
    calls = harness_calls(tmp_path)
    cells = [c for c in calls if "run_evaluation" in c]
    assert len(cells) == 6
    assert all("--no-judge" in c and "--trials 5" in c for c in cells)
    methods = [c.split("--method ")[1].split()[0] for c in cells]
    assert sorted(set(methods)) == ["lg_native_inhouse",
                                    "lg_replicated_inhouse",
                                    "lg_shared_inhouse"]
    assert any("--functional" in c for c in calls)


def test_a_failed_criterion_fails_the_functional_check(tmp_path):
    aios = tree(tmp_path)
    done = run(tmp_path, aios, STAGE="functional", SIM_FC="FAIL")
    assert done.returncode == 1
    assert "FUNCTIONAL CHECK FAILED" in done.stdout


def test_the_cells_then_the_aios_cells_on_one_server(tmp_path):
    aios = tree(tmp_path)
    done = run(tmp_path, aios, STAGE="cells")
    assert done.returncode == 0, done.stdout + done.stderr
    calls = [c for c in harness_calls(tmp_path) if "run_evaluation" in c]
    assert len(calls) == 12
    assert all("--trials 30" in c and "--no-judge" in c for c in calls)
    lg = [c for c in calls if "--method lg_" in c]
    assert calls[:6] == lg
    aios_methods = sorted(c.split("--method ")[1].split()[0]
                          for c in calls[6:])
    assert aios_methods == ["kernel_shared", "kernel_shared",
                            "native_inhouse", "native_inhouse",
                            "replicated_inhouse", "replicated_inhouse"]
    assert "server and digests: 1 distinct over 12 files" in done.stdout
    assert "SECOND RUNTIME CELLS DONE" in done.stdout


def test_a_server_that_changed_between_the_runtimes_fails(tmp_path):
    aios = tree(tmp_path)
    done = run(tmp_path, aios, STAGE="cells", SIM_AIOS_VERSION="0.40.17")
    assert done.returncode == 1
    assert "SERVER OR DIGEST DIFFERS" in done.stdout


def test_no_sandbox_stops_the_run(tmp_path):
    aios = tree(tmp_path, sandbox=False)
    done = run(tmp_path, aios, STAGE="functional",
               SANDBOX_EXEC="no-such-sandbox-exec")
    assert done.returncode == 1
    assert "sandbox-exec is not available" in done.stderr
    assert not harness_calls(tmp_path)


def test_a_listening_kernel_stops_a_langgraph_cell(tmp_path):
    aios = tree(tmp_path, port_used=True)
    done = run(tmp_path, aios, STAGE="functional")
    assert done.returncode == 1
    assert "a LangGraph cell runs with no kernel" in done.stderr
    assert not [c for c in harness_calls(tmp_path) if "run_evaluation" in c]


@pytest.mark.parametrize("missing", ["TAG", "RUN_PREFIX", "OUTROOT"])
def test_the_required_settings(tmp_path, missing):
    aios = tree(tmp_path)
    done = run(tmp_path, aios, STAGE="functional", **{missing: ""})
    assert done.returncode == 1


def test_heads_not_at_the_tag_stop_the_run(tmp_path):
    aios = tree(tmp_path)
    v2.executable(tmp_path / "bin" / "git", """#!/bin/bash
case "$*" in
    *rev-parse*HEAD*) echo bbb ;;
    *rev-parse*) echo aaa ;;
esac
exit 0
""")
    done = run(tmp_path, aios, STAGE="functional")
    assert done.returncode == 1
    assert "is not at t22" in done.stderr


def test_a_cell_run_again_gets_a_fresh_store_and_users(tmp_path):
    """A cell that failed is run again whole on a new store, under a new
    run id (so new users): the failed attempt's rows are not read."""
    aios = tree(tmp_path)
    extra = {"STAGE": "functional", "SIM_FAIL_METHOD": "lg_native_inhouse",
             "SIM_FAIL_ONCE": str(tmp_path / "failed-once")}
    first = run(tmp_path, aios, **extra)
    assert first.returncode == 1 and "FAILED" in first.stdout
    second = run(tmp_path, aios, **extra)
    assert second.returncode == 0, second.stdout + second.stderr
    lines = harness_calls(tmp_path)
    runs = [l for l in lines if "--method lg_native_inhouse" in l]
    stores = [lines[lines.index(l) + 1] for l in runs]
    ids = [l.split("--run-id ")[1].split()[0] for l in runs]
    assert len(runs) == 3  # failed h0, then h0 and h2 again
    assert ids[0] != ids[1] and stores[0] != stores[1]


def test_an_aios_cell_run_again_gets_a_new_prefix(tmp_path):
    """The AIOS reference cells run under a prefix new for every launch
    (known issue 36): a cell run again uses new stores and users."""
    aios = tree(tmp_path)
    extra = {"STAGE": "cells", "SIM_FAIL_METHOD": "native_inhouse",
             "SIM_FAIL_ONCE": str(tmp_path / "failed-once")}
    first = run(tmp_path, aios, **extra)
    assert first.returncode == 1
    import time
    time.sleep(1.1)  # the prefix's clock is to the second
    second = run(tmp_path, aios, **extra)
    assert second.returncode == 0, second.stdout + second.stderr
    runs = [l for l in harness_calls(tmp_path)
            if "--method native_inhouse" in l]
    ids = [l.split("--run-id ")[1].split()[0] for l in runs]
    assert len(ids) == 3 and ids[0].split("-")[0] != ids[1].split("-")[0]


def test_a_resumed_run_skips_its_finished_cells(tmp_path):
    """S02: a cell already finished is not run again on resume."""
    aios = tree(tmp_path)
    assert run(tmp_path, aios, STAGE="functional").returncode == 0
    before = len([l for l in harness_calls(tmp_path)
                  if "run_evaluation" in l])
    again = run(tmp_path, aios, STAGE="functional")
    assert again.returncode == 0
    after = len([l for l in harness_calls(tmp_path)
                 if "run_evaluation" in l])
    assert before == after == 6
    assert again.stdout.count(" skip ") == 6


def test_the_cells_archive_once_with_the_aios_cells_inside(tmp_path):
    """ARCHIVE is the whole run's: the AIOS reference driver it calls
    must not archive its own half there first (Subtask 22's scored run:
    the sub-driver inherited ARCHIVE, copied aios/ to its top, and the
    outer archive was refused)."""
    aios = tree(tmp_path)
    done = run(tmp_path, aios, STAGE="cells", **v2.archiving(tmp_path))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ARCHIVE REFUSED" not in done.stdout
    assert done.stdout.count("archiving ") == 1
    copied = tmp_path / "artifacts" / "run1"
    assert (copied / "aios" / "qwen").is_dir()
    assert (copied / "cells" / "qwen").is_dir()
    assert not (copied / "qwen").exists()

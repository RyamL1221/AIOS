"""The LongMemEval driver (scripts/run_lme_v1.sh; NeurIPS Subtask 21):
decision 8's settings, a fresh kernel and store per cell, the
calibration's judge window, the frozen tag for the scored cells, and
resumes that re-run an unfinished cell whole.

The real script runs in a temporary tree, with stubs for git, lsof,
curl, the kernel, set_memory_mode.py and the Cerebrum harness.
"""
import json
import os
import stat
import subprocess
import time
from pathlib import Path

DRIVER = Path(__file__).resolve().parents[3] / "scripts" / "run_lme_v1.sh"

KERNEL = """#!/bin/bash
if [ "$1" = "scripts/set_memory_mode.py" ]; then
    echo "$*" >> "$SIM_LOG"; exit 0
fi
if [ "$1" = "-m" ] && [ "$2" = "uvicorn" ]; then
    [ -n "${SIM_KERNEL_LINE:-}" ] && echo "$SIM_KERNEL_LINE"
    exec sleep 600
fi
exit 0
"""

HARNESS = """#!/bin/bash
echo "harness $*" >> "$SIM_LOG"
if [ "$1" = "-c" ]; then echo "3,4"; exit 0; fi
mod=$2; shift 2
case $mod in
benchmarks.shared_memory.lme_run)
    while [ $# -gt 0 ]; do
        case $1 in
            --cell) cell=$2; shift ;; --h) h=$2; shift ;;
            --output) out=$2; shift ;; --run-id) run=$2; shift ;;
        esac
        shift
    done
    [ "$run" = "${SIM_FAIL_RUN:-}" ] && { mkdir -p "$out"; exit 1; }
    mkdir -p "$out"
    echo '{"complete": true, "failed_trials": [], "commits": {"harness": "0123abc", "kernel": "0123abc"}}' > "$out/results_${cell}_h$h.json" ;;
benchmarks.shared_memory.lme_analysis)
    while [ $# -gt 0 ]; do
        case $1 in --out) out=$2; shift ;; esac; shift
    done
    echo '{"decision": "GO ON", "g": 0.4, "f": 0.7, "power": {"210": 0.5}, "passed": true, "rule": {"outcome": "MIXED"}}' > "$out" ;;
esac
exit 0
"""

STUBS = {
    "git": 'case "$*" in *rev-parse*) echo 0123abc ;; esac\nexit 0\n',
    "lsof": "exit 1\n",
    "curl": "exit 0\n",
}


def executable(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


def tree(tmp_path: Path) -> Path:
    aios = tmp_path / "AIOS"
    config = aios / "aios" / "config" / "config.yaml"
    config.parent.mkdir(parents=True)
    config.write_text("memory: {}\n")
    (aios / ".env").write_text("")
    executable(aios / ".venv" / "bin" / "python", KERNEL)
    (aios / "scripts").mkdir()
    executable(tmp_path / "Cerebrum" / ".venv" / "bin" / "python",
               HARNESS)
    for name, body in STUBS.items():
        executable(tmp_path / "bin" / name, "#!/bin/bash\n" + body)
    return aios


def launch(aios: Path, mode: str, prefix="t1", outroot="results/sim",
           **extra) -> subprocess.CompletedProcess:
    time.sleep(1.1)
    env = {**os.environ,
           "PATH": f"{aios.parent / 'bin'}:{os.environ['PATH']}",
           "MODE": mode, "SIM_LOG": str(aios.parent / "sim.log"),
           **extra}
    for key, value in (("RUN_PREFIX", prefix), ("OUTROOT", outroot)):
        if value:
            env[key] = value
        else:
            env.pop(key, None)
    return subprocess.run(["bash", str(DRIVER)], cwd=aios, env=env,
                          capture_output=True, text=True, timeout=120)


def calls(aios: Path, kind: str) -> list:
    lines = (aios.parent / "sim.log").read_text().splitlines()
    if kind == "mode":
        return [x for x in lines if x.startswith("scripts/set_memory_mode")]
    return [x for x in lines if f"-m benchmarks.shared_memory.{kind}" in x]


def test_the_calibration_runs_its_two_cells_then_the_primary_judge(
        tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "calibration", JUDGE_SPEND_APPROVED="1")
    assert result.returncode == 0, result.stdout + result.stderr
    runs = calls(aios, "lme_run")
    assert [r.split("--cell ")[1].split()[0] for r in runs] == [
        "kernel", "no_memory"]
    assert all("--role calibration" in r for r in runs)
    assert not any("--require-tag" in r for r in runs)
    modes = calls(aios, "mode")
    assert all("--k 10 --budget 2000" in m and "--supersession off" in m
               and "--ablate none" in m and "--provider in-house" in m
               for m in modes), modes
    assert "--kernel-memory on --extract off" in modes[0]
    assert "--kernel-memory off" in modes[-1]  # the judge window
    paths = [m.split("--inhouse-path ")[1].split()[0]
             for m in modes if "--inhouse-path" in m]
    assert len(paths) == 2 and len(set(paths)) == 2
    judges = [c for c in calls(aios, "lme_judge") if " judge --judge" in c]
    assert len(judges) == 1 and "--judge primary" in judges[0]
    assert "calibration: GO ON" in result.stdout
    assert (aios / "aios" / "config" / "config.yaml").read_text() == \
        "memory: {}\n"


def test_the_scored_cells_need_the_frozen_tag(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "scored")
    assert result.returncode == 0, result.stdout + result.stderr
    runs = calls(aios, "lme_run")
    assert len(runs) == 8
    assert all("--require-tag neurips-subtask-21-code" in r
               and "--role scored" in r for r in runs)
    modes = calls(aios, "mode")
    agent = [m for m, r in zip(modes, runs)
             if "--cell replicated" in r or "--cell native" in r]
    assert len(agent) == 4
    assert all("--kernel-memory off" in m for m in agent)


def test_the_functional_check_runs_its_questions(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "fc")
    assert result.returncode == 0, result.stdout + result.stderr
    runs = calls(aios, "lme_run")
    assert len(runs) == 8 and all("--trials 3,4" in r for r in runs)
    assert "functional check: passed=True" in result.stdout


def test_a_resume_reruns_the_unfinished_cell_whole(tmp_path):
    aios = tree(tmp_path)
    first = launch(aios, "calibration", JUDGE_SPEND_APPROVED="1",
                   SIM_FAIL_RUN="t1-no_memory_h0")
    assert first.returncode == 1 and "FAILED no_memory_h0" in first.stdout
    second = launch(aios, "calibration", JUDGE_SPEND_APPROVED="1")
    assert second.returncode == 0, second.stdout
    assert "skip kernel_h0" in second.stdout
    assert "start no_memory_h0" in second.stdout
    out = aios.parent / "Cerebrum" / "results" / "sim"
    attempts = (out / "attempts.log").read_text()
    assert "unfinished attempt moved" in attempts
    assert list(out.glob("no_memory_h0.attempt-*"))


def test_an_agent_cell_with_kernel_memory_ops_stops(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "scored",
                    SIM_KERNEL_LINE="add_memory: agent=x")
    assert result.returncode == 1
    assert "MEMORY OPS IN KERNEL LOG" in result.stdout


def test_a_run_needs_its_prefix_outroot_and_mode(tmp_path):
    aios = tree(tmp_path)
    assert launch(aios, "scored", prefix="").returncode == 1
    assert launch(aios, "scored", outroot="").returncode == 1
    assert launch(aios, "grid").returncode == 1


def test_no_judge_runs_without_the_users_approval(tmp_path):
    """Standing rule 7 (DEV_STATUS rule 8): no paid judge call without the
    user's yes for that window. Without JUDGE_SPEND_APPROVED=1 the
    calibration runs its cells, states the judge's cost and stops."""
    aios = tree(tmp_path)
    result = launch(aios, "calibration")
    assert result.returncode == 3, result.stdout + result.stderr
    assert calls(aios, "lme_judge") == [
        c for c in calls(aios, "lme_judge") if " cost " in c]
    assert any(" cost " in c for c in calls(aios, "lme_judge"))
    assert "awaiting the user's approval" in result.stdout
    assert len(calls(aios, "lme_run")) == 2
    judge = launch(aios, "judge")
    assert judge.returncode == 3
    assert not any(" judge --judge" in c
                   for c in calls(aios, "lme_judge"))
    # Only the value 1 approves (the mutation run).
    for value in ("0", "no"):
        refused = launch(aios, "judge", JUDGE_SPEND_APPROVED=value)
        assert refused.returncode == 3, refused.stdout + refused.stderr
    assert not any(" judge --judge" in c
                   for c in calls(aios, "lme_judge"))


def test_fc12_states_its_cost_and_needs_approval(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "fc12")
    assert result.returncode == 3, result.stdout + result.stderr
    assert "awaiting the user's approval" in result.stdout
    assert not calls(aios, "lme_run")
    assert not [m for m in calls(aios, "mode")]  # no kernel set up
    approved = launch(aios, "fc12", JUDGE_SPEND_APPROVED="1")
    assert approved.returncode == 0, approved.stdout + approved.stderr
    fc12 = [c for c in calls(aios, "lme_judge") if " fc12 " in c]
    assert len(fc12) == 2 and "kernel_h0/results_kernel_h0.json" in fc12[1]
    assert "--kernel-memory off" in calls(aios, "mode")[-1]


def test_a_submitted_claude_batch_is_collected_not_resubmitted(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "fc12", JUDGE_SPEND_APPROVED="1",
                    CLAUDE_BATCH="msgbatch_x")
    assert result.returncode == 0, result.stdout + result.stderr
    fc12 = [c for c in calls(aios, "lme_judge") if " fc12 " in c]
    assert all("--claude-batch msgbatch_x" in c for c in fc12)
    judge = launch(aios, "judge", JUDGE_SPEND_APPROVED="1",
                   CLAUDE_BATCH="msgbatch_y", JUDGES="claude")
    claude = [c for c in calls(aios, "lme_judge")
              if " judge --judge claude" in c]
    assert claude and all("--claude-batch msgbatch_y" in c for c in claude)


def test_the_extensions_judge_window_and_the_rule_at_240(tmp_path):
    """R3: every judge on the extension's four rule cells, then the rule
    at 240 per judge, each cell's two files (the scored run's, PRIOR,
    and the extension's) and both windows' labels; the agreement of
    each other judge with the primary over both windows."""
    aios = tree(tmp_path)
    assert launch(aios, "extension_judge",
                  JUDGE_SPEND_APPROVED="1").returncode == 1  # no PRIOR
    held = launch(aios, "extension_judge", PRIOR="results/prior")
    assert held.returncode == 3, held.stdout + held.stderr
    assert "awaiting the user's approval" in held.stdout
    assert not calls(aios, "lme_run")
    assert not any(" judge --judge" in c for c in calls(aios, "lme_judge"))
    costs = [c for c in calls(aios, "lme_judge") if " cost " in c]
    assert len(costs) == 3 and all(c.count("results_") == 4 for c in costs)
    result = launch(aios, "extension_judge", PRIOR="results/prior",
                    JUDGE_SPEND_APPROVED="1")
    assert result.returncode == 0, result.stdout + result.stderr
    judges = [c for c in calls(aios, "lme_judge") if " judge --judge" in c]
    assert [j.split("--judge ")[1].split()[0] for j in judges] == [
        "primary", "gpt54", "claude"]
    assert all(j.count("results_") == 4 and "results/sim/" in j
               and "results/prior/" not in j for j in judges)
    analyses = calls(aios, "lme_analysis")
    rules = [a for a in analyses if " rule " in a]
    assert len(rules) == 3
    for judge, rule in zip(("primary", "gpt54", "claude"), rules):
        assert rule.count("results/prior/") == 5  # 4 cells + labels
        assert rule.count("results/sim/") == 6   # 4 cells + labels + out
        # Both windows' labels are this judge's (the mutation run).
        assert rule.count(f"labels_{judge}.jsonl") == 2
        assert all(f"results_{c}.json" in rule for c in (
            "kernel_h0", "replicated_h0", "kernel_h2", "replicated_h2"))
    agreements = [a for a in analyses if " agreement " in a]
    assert len(agreements) == 2
    assert "outcome at 240: MIXED" in result.stdout


def test_the_rule_at_240_is_computed_only_for_the_judges_that_ran(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "extension_judge", PRIOR="results/prior",
                    JUDGE_SPEND_APPROVED="1", JUDGES="primary")
    assert result.returncode == 0, result.stdout + result.stderr
    analyses = calls(aios, "lme_analysis")
    assert len([a for a in analyses if " rule " in a]) == 1
    assert not [a for a in analyses if " agreement " in a]


def test_no_outcome_is_printed_without_the_primary_judge(tmp_path):
    aios = tree(tmp_path)
    result = launch(aios, "extension_judge", PRIOR="results/prior",
                    JUDGE_SPEND_APPROVED="1", JUDGES="gpt54")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "outcome at 240" not in result.stdout
    assert "Traceback" not in result.stdout + result.stderr

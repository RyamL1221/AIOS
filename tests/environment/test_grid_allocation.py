"""The whole grid as one Slurm allocation (scripts/run_grid.py,
``--where allocation``; NeurIPS Subtask 23b, docs/FULL_GRID.md, "On
iLab"): up to N cells at once, one per GPU, each still a job of its own;
the probe first; a resume after an allocation ends; a stage with its
ceiling and no person present; the disk by quota; what ran beside a cell.
The cells' jobs are a small script here; their processes are real."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(Path(__file__).parent))
import grid_job  # noqa: E402
import run_grid  # noqa: E402
from test_grid_driver import PROBE, cell, finish  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (ROOT.parent / "Cerebrum" / "benchmarks").exists(),
    reason="needs the Cerebrum checkout beside AIOS")

# A cell's job: what it is told in ENDS, after SLEEP seconds; it notes its
# GPU and its times.
JOB = f"""
import json, os, sys, time
sys.path.insert(0, {str(Path(__file__).parent)!r})
sys.path.insert(0, {str(ROOT / "scripts")!r})
from test_grid_driver import finish
folder = sys.argv[1]
job = json.load(open(folder + "/job.json"))
name = job["cell"]["name"]
how = json.loads(os.environ.get("ENDS", "{{}}")).get(name, {{}})
start = time.time()
open(folder + "/claimed", "w").close()
open(folder + "/started.json", "w").write(json.dumps({{"at": "x"}}))
time.sleep(how.pop("sleep", float(os.environ.get("SLEEP", "0.3"))))
size, version = how.pop("bytes", 0), how.pop("version", None)
runners = how.pop("runners", None)
json.dump({{"gpu": os.environ.get("CUDA_VISIBLE_DEVICES"), "start": start,
           "end": time.time()}}, open(folder + "/seen.json", "w"))
finish(__import__("pathlib").Path(folder), **how)
if size:
    open(folder + "/stores.tar.gz", "wb").write(b"\\0" * size)
if version or runners:
    record = json.load(open(folder + "/probe.json"))
    record["server"]["version"] = version or record["server"]["version"]
    record["runners"] = runners or record["runners"]
    json.dump(record, open(folder + "/probe.json", "w"))
"""


@pytest.fixture
def alloc(tmp_path, monkeypatch):
    """``make(plan, gpus, allocation, **options)``: a Grid over one folder
    with an Allocation launcher whose jobs are ``JOB``."""
    script = tmp_path / "job.py"
    script.write_text(JOB)
    monkeypatch.setattr(run_grid, "JOB", script)
    monkeypatch.setattr(run_grid, "PYTHON", Path(sys.executable))
    monkeypatch.setattr(run_grid, "WAIT_SECONDS", 0.05)
    real = run_grid.same_code
    monkeypatch.setattr(run_grid, "same_code", lambda commits, where=None:
                        real(commits, where) if where else [])
    for module in (run_grid, grid_job):
        monkeypatch.setattr(module, "git", lambda repo, *a: SimpleNamespace(
            returncode=0, stdout="c0\n"))

    def make(plan, gpus=("0", "1"), allocation="A1", site=None, **options):
        site = {**run_grid.LOCAL_SITE, "slurm": {"max_paid_jobs": 8},
                **(site or {})}
        launcher = run_grid.Allocation(site, list(gpus), allocation)
        options.setdefault("approved", {})
        options.setdefault("role", "grid")
        options.setdefault("prefix", "p")
        return lambda: run_grid.Grid(tmp_path / "root", plan=plan,
                                     site=site, launcher=launcher,
                                     **options), launcher

    make.root = tmp_path / "root"
    return make


def look(make):
    """A Grid that reads the folder, with nothing started."""
    grid = make()
    grid.frozen = json.loads((grid.root / "grid.json").read_text())
    return grid


def seen(root):
    return {p.parent.name: json.loads(p.read_text())
            for p in root.glob("**/seen.json")}


def overlap(a, b):
    return a["start"] < b["end"] and b["start"] < a["end"]


def test_an_allocation_runs_one_cell_per_gpu_at_once(alloc):
    plan = [cell(n) for n in "abcde"]
    make, launcher = alloc(plan, gpus=("GPU-x", "GPU-y"))
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    times = seen(alloc.root)
    cells = {k: v for k, v in times.items() if k != "probe"}
    assert set(cells) == set("abcde")
    # The probe first, alone, on the allocation's first GPU.
    probe = times["probe"]
    assert probe["gpu"] == "GPU-x"
    assert all(probe["end"] <= c["start"] for c in cells.values())
    # Never more than two at once, never two on one GPU.
    for name, one in cells.items():
        assert one["gpu"] in ("GPU-x", "GPU-y")
        beside = [o for k, o in cells.items() if k != name
                  and overlap(one, o)]
        assert len(beside) <= 1
        assert all(o["gpu"] != one["gpu"] for o in beside)
    assert any(overlap(cells["a"], cells["b"]) for _ in [0])
    # Each says what ran beside it.
    record = json.loads((alloc.root / "cells/a/concurrency.json"
                         ).read_text())
    assert record["beside_max"] == 1 and "b" in record["beside"]
    assert record["allocation"] == "A1" and record["gpu"] == "GPU-x"
    job = json.loads((alloc.root / "cells/a/job.json").read_text())
    assert job["allocation"] == "A1" and job["where"] == "allocation"


def test_a_cell_that_must_run_alone_runs_alone(alloc):
    """Its races (late writes, stale reads) are timed: no cell beside."""
    plan = [cell("a"), {**cell("conc"), "alone": True}, cell("b"),
            cell("c")]
    make, launcher = alloc(plan, gpus=("0", "1", "2"))
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    times = seen(alloc.root)
    for name in "abc":
        assert not overlap(times["conc"], times[name])
    record = json.loads((alloc.root / "cells/conc/concurrency.json"
                         ).read_text())
    assert record["beside_max"] == 0 and record["beside"] == []


def test_every_allocation_probes_first_and_must_match(alloc, monkeypatch):
    plan = [cell("a"), cell("b")]
    make, launcher = alloc(plan, stage="v1", only=["a"])
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    monkeypatch.setenv("ENDS", json.dumps({"probe": {"version": "0.40.21"}}))
    make, launcher = alloc(plan, allocation="A2")
    with pytest.raises(run_grid.Stop, match="0.40.21"):
        run_grid.allocate(make, launcher)
    assert not (alloc.root / "cells/b").exists()
    assert (alloc.root / "allocations/A2/probe/probe.json").exists()


def lost_in(root, name, allocation):
    """A cell's folder as an allocation that ended left it."""
    folder = root / "cells" / name
    folder.mkdir(parents=True)
    (folder / "job.json").write_text(json.dumps({
        "role": "grid", "cell": cell(name), "allocation": allocation,
        "run_id": f"p-1--{name}"}))
    for file in ("claimed", "submitted.json", "started.json"):
        (folder / file).write_text("{}")


def test_a_dry_runs_allocation_has_no_load_settings_to_compare(
        alloc, monkeypatch):
    """The stub server's runners are "not checked"; every allocation
    of a dry run still probes."""
    monkeypatch.setenv("ENDS", json.dumps({"probe": {
        "runners": {"not checked": "dry run"}}}))
    for allocation in ("A1", "A2"):
        make, launcher = alloc([cell("a"), cell("b")], role="dry_run",
                               users=2, allocation=allocation)
        assert run_grid.allocate(make, launcher) == run_grid.DONE


def test_cells_cut_off_by_the_allocations_end_run_again_freely(alloc):
    """A cancelled or lost allocation is no fault of the eight cells it
    ran: not an interruption of theirs, no failure in a row."""
    plan = [cell(n) for n in "abcdefgh"]
    make, launcher = alloc(plan, only=["a"])
    run_grid.allocate(make, launcher)
    for name in "bcdefg":
        lost_in(alloc.root, name, "A1")
    make, launcher = alloc(plan, allocation="A2")
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    grid = look(make)
    for name in "bcdefg":
        assert grid.interruptions(cell(name)) == 0
        assert grid.state(cell(name)) == "complete"
    (aside,) = (alloc.root / "set_aside").glob("b_*")
    assert json.loads((aside / "why.json").read_text()) == [
        "the allocation ended"]
    # Again: each allocation is the user's own submission.
    run_grid.shutil.rmtree(alloc.root / "cells" / "b")
    lost_in(alloc.root, "b", "A2")
    make, launcher = alloc(plan, allocation="A3")
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    assert look(make).state(cell("b")) == "complete"


def test_a_cell_whose_job_died_under_a_running_allocation_is_its_own(
        alloc):
    """Its own fault: once more, then set aside."""
    plan = [cell("a"), cell("b")]
    make, launcher = alloc(plan)
    os.environ["ENDS"] = json.dumps({"a": {"end": "lost"}})
    try:
        assert run_grid.allocate(make, launcher) == run_grid.STOPPED
    finally:
        del os.environ["ENDS"]
    grid = look(make)
    assert "interrupted twice" in grid.state(cell("a"))
    assert grid.state(cell("b")) == "complete"


def test_complete_cells_stay_complete_over_allocations(alloc):
    plan = [cell(n) for n in "abc"]
    make, launcher = alloc(plan, only=["a", "b"])
    run_grid.allocate(make, launcher)
    before = {n: (alloc.root / f"cells/{n}/cell.json").read_text()
              for n in "ab"}
    make, launcher = alloc(plan, allocation="A2")
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    assert {n: (alloc.root / f"cells/{n}/cell.json").read_text()
            for n in "ab"} == before
    assert set(seen(alloc.root)) == {"probe", "a", "b", "c"}


# -- a stage with no person present -------------------------------------------

def test_an_allocation_runs_its_stage_alone(alloc):
    plan = [cell("a"), cell("b", "core"), cell("c")]
    make, launcher = alloc(plan, stage="v1")
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    assert set(seen(alloc.root)) == {"probe", "a", "c"}


def test_a_stage_without_a_yes_runs_its_free_cells_and_ends(alloc):
    """It never waits for anybody: the paid cells are passed over."""
    plan = [cell("a"), cell("p", paid=True), cell("b")]
    make, launcher = alloc(plan, stage="v1")
    assert run_grid.allocate(make, launcher) == run_grid.STOPPED
    assert set(seen(alloc.root)) == {"probe", "a", "b"}


def test_at_the_ceiling_the_running_cells_finish_and_the_job_ends(alloc):
    """Two paid cells at once under a yes for both; the first meets its
    ceiling: the second is not cut off, and no third starts."""
    plan = [cell(n, paid=True) for n in "abc"]
    os.environ["ENDS"] = json.dumps({
        "a": {"end": "failed", "why": ["stopped at the ceiling"],
              "ceiling": True, "sleep": 0.1},
        "b": {"sleep": 1.0}})
    try:
        make, launcher = alloc(plan, approved={"v1": 0.8})
        assert run_grid.allocate(make, launcher) == run_grid.CEILING
    finally:
        del os.environ["ENDS"]
    grid = look(make)
    assert grid.state(cell("b")) == "complete"
    assert grid.state(cell("c")) == "absent"


# -- the disk by quota --------------------------------------------------------

def test_the_grid_stops_before_its_quota(alloc, tmp_path, capsys):
    """The filesystem is 30 TB free; the user's share of it is not."""
    plan = [cell(n) for n in "abcd"]
    quota = [{"path": str(tmp_path), "budget_bytes": 3_000_000}]
    os.environ["ENDS"] = json.dumps({n: {"bytes": 1_000_000}
                                     for n in "abcd"})
    try:
        make, launcher = alloc(plan, gpus=("0",), site={
            "quota": quota, "cell_bytes_guess": 1000})
        status = run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]
    out = capsys.readouterr().out
    assert status == run_grid.STOPPED
    assert "a: 1.0 MB" in out and "quota" in out
    grid = look(make)
    done = [n for n in "abcd" if grid.state(cell(n)) == "complete"]
    assert 1 <= len(done) <= 2
    assert grid.disk()[0]["used"] <= 3_000_000


def test_what_is_measured_is_the_grids_own(tmp_path):
    grid_root = tmp_path / "users" / "grid"
    grid_root.mkdir(parents=True)
    (grid_root / "x").write_bytes(b"\0" * 50_000)
    (tmp_path / "users" / "other").write_bytes(b"\0" * 900_000)
    found = run_grid.used_bytes([grid_root], tmp_path / "users")
    assert 50_000 <= found < 200_000
    assert run_grid.used_bytes([grid_root], tmp_path / "home") == 0
    assert run_grid.used_bytes([None, grid_root / "gone"], tmp_path) == 0


# -- the script and the key ---------------------------------------------------

SITE = {"ollama": {"binary": "o", "models": "m"},
        "neo4j": {"singularity": "n.sif"}, "env_file": "/k/grid.env",
        "scratch": "/tmp", "quota": [{"path": "/common/users",
                                      "budget_bytes": 30_000_000_000}],
        "slurm": {"partition": "unlimited", "gres": "gpu:a4500:1",
                  "gpu_type": "a4500", "gpus": 8, "cpus": 32,
                  "mem_gb": 256, "max_hours": None, "max_jobs": 1,
                  "max_paid_jobs": 4, "extra": []}}


def test_the_allocations_script(tmp_path, monkeypatch):
    monkeypatch.setenv("AZURE_API_KEY", "a-secret-of-this-shell")
    site = tmp_path / "site.json"
    site.write_text(json.dumps(SITE))
    path = run_grid.allocation_script(
        tmp_path / "grid", site, run_grid.load_site(site), [
            "--role", "grid", "--prefix", "g1", "--stage", "v1",
            "--approve", "v1:300"])
    text = path.read_text()
    options = [line[8:] for line in text.splitlines()
               if line.startswith("#SBATCH ")]
    assert "--gres=gpu:a4500:8" in options and "--nodes=1" in options
    assert "--export=NONE" in options and "--no-requeue" in options
    assert "--partition=unlimited" in options and "--mem=256G" in options
    assert not [o for o in options if o.startswith(("--time", "--signal"))]
    assert f"--output={tmp_path / 'grid'}/allocations/slurm-%j.out" \
        in options
    last = text.rstrip().splitlines()[-1]
    assert "--where allocation" in last and "--approve v1:300" in last
    assert f"--site {site}" in last and "--stage v1" in last
    assert "a-secret-of-this-shell" not in text
    assert subprocess.run(["bash", "-n", str(path)]).returncode == 0


@pytest.mark.parametrize("change, why", [
    ({"gpus": 9}, "gpus"), ({"gpus": 0}, "gpus"),
    ({"gpu_type": "a 4500"}, "gpu_type")])
def test_an_allocation_asks_for_one_kind_and_at_most_eight(
        tmp_path, change, why):
    site = tmp_path / "site.json"
    site.write_text(json.dumps({**SITE, "slurm": {**SITE["slurm"],
                                                  **change}}))
    with pytest.raises(run_grid.Stop, match=why):
        run_grid.load_site(site)


def test_a_quota_is_a_path_and_a_number_of_bytes(tmp_path):
    for quota in ([{"path": "rel", "budget_bytes": 1}],
                  [{"path": "/x", "budget_bytes": "1"}],
                  [{"path": "/x"}], {"path": "/x", "budget_bytes": 1}):
        site = tmp_path / "site.json"
        site.write_text(json.dumps({**SITE, "quota": quota}))
        with pytest.raises(run_grid.Stop, match="quota"):
            run_grid.load_site(site)


def test_slurms_own_files_are_searched_for_the_key(alloc, tmp_path):
    """The allocation's script and output, which no cell's search sees."""
    key = "-".join(["not", "a", "key"] * 2)
    plan = [cell("a")]
    make, launcher = alloc(plan)
    run_grid.allocate(make, launcher)
    out = alloc.root / "allocations" / "slurm-7.out"
    out.write_text(f"Traceback ... {key}\n")
    grid = look(make)
    grid.secrets = [key]
    with pytest.raises(run_grid.Stop, match="the key is in.*slurm-7.out"):
        grid.scan_slurm_files()
    out.write_text("fine\n")
    (alloc.root / "cells/a/job.out").write_text(key)
    with pytest.raises(run_grid.Stop, match="cells/a/job.out"):
        grid.scan_slurm_files()


def test_the_gpus_of_the_allocation(monkeypatch):
    """Slurm's numbers, or nvidia-smi's ids when it lists the same GPUs."""
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1")
    rows = [{"index": "0", "uuid": "GPU-a"}, {"index": "1", "uuid": "GPU-b"}]
    assert run_grid.allocation_gpus(lambda: rows) == ["GPU-a", "GPU-b"]
    assert run_grid.allocation_gpus(lambda: []) == ["0", "1"]
    with pytest.raises(run_grid.Stop, match="cannot tell"):
        run_grid.allocation_gpus(lambda: rows[:1])
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES")
    with pytest.raises(run_grid.Stop, match="no GPU"):
        run_grid.allocation_gpus(lambda: rows)


def submit_dry(tmp_path, *only):
    site = tmp_path / "site.json"
    site.write_text(json.dumps({**SITE, "quota": [
        {"path": str(tmp_path), "budget_bytes": 10 ** 9}]}))
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_grid.py"), "--role",
         "dry_run", "--prefix", "i1", "--users", "3", "--where", "slurm",
         "--site", str(site), "--submit-allocation", "--no-submit",
         "--root", str(tmp_path / "r"),
         *[w for name in only for w in ("--only", name)]],
        capture_output=True, text=True, timeout=300,
        env={**{k: v for k, v in os.environ.items()
                if k not in ("GRID_SPEND_APPROVED", "PYTHONPATH")},
             "AIOS_NETWORK_GUARD": "1",
             "PYTHONPATH": str(ROOT / "tests" / "ci" / "guard")})


def test_a_submission_checks_its_cells_before_it_writes(tmp_path):
    """A misspelled cell is said at the login node, not on the GPUs."""
    done = submit_dry(tmp_path, "no_such_cell")
    assert done.returncode == run_grid.REFUSED, done.stdout[-500:]
    assert "no such cell" in done.stdout
    assert not (tmp_path / "r" / "allocations").exists()
    done = submit_dry(tmp_path, "v2_qwen_inhouse_kernel_h2")
    assert done.returncode == 0, done.stdout[-800:]
    (script,) = (tmp_path / "r" / "allocations").glob("job-*.sh")
    assert f"not submitted: sbatch {script}" in done.stdout
    last = script.read_text().rstrip().splitlines()[-1]
    assert "--only v2_qwen_inhouse_kernel_h2 --users 3" in last
    assert "--role dry_run" in last and "--where allocation" in last


# -- the review's findings ----------------------------------------------------

def test_a_cell_run_again_in_the_same_allocation_is_its_new_job(
        alloc, monkeypatch):
    """Its folder is the old one's: the old job's end is not the new
    one's."""
    marker = alloc.root.parent / "once"
    monkeypatch.setenv("ENDS", json.dumps({}))
    script = run_grid.JOB
    script.write_text(script.read_text().replace(
        "how = json.loads", f"""once = {str(marker)!r}
how = {{"end": "lost"}} if name == "a" and not os.path.exists(once) \\
    else None
if how is not None:
    open(once, "w").close()
how = how if how is not None else json.loads""", 1))
    plan = [cell("a"), cell("b"), cell("c")]
    make, launcher = alloc(plan)
    assert run_grid.allocate(make, launcher) == run_grid.DONE
    grid = look(make)
    assert all(grid.state(cell(n)) == "complete" for n in "abc")


def test_no_free_gpu_is_said_not_raised(alloc):
    make, launcher = alloc([cell("a")], gpus=("0",))
    launcher.children[alloc.root / "x"] = (SimpleNamespace(
        poll=lambda: None), "0")
    with pytest.raises(run_grid.Stop, match="no free GPU"):
        launcher.start(alloc.root / "y", cell("y"))


def test_cells_cut_off_by_scancel_are_no_failures_in_a_row(alloc):
    """A cancelled allocation's jobs write interrupted.json: they are
    still the allocation's ending, not the cells'."""
    plan = [cell(n) for n in "abcdefgh"]
    make, launcher = alloc(plan, only=["a"])
    run_grid.allocate(make, launcher)
    for name in "bcdef":
        lost_in(alloc.root, name, "A1")
        (alloc.root / "cells" / name / "interrupted.json").write_text(
            json.dumps({"why": "SIGTERM", "at": "2999-01-01T00:00:00"}))
    os.environ["ENDS"] = json.dumps({"g": {"end": "failed",
                                           "why": ["x"]}})
    try:
        make, launcher = alloc(plan, allocation="A2")
        assert run_grid.allocate(make, launcher) == run_grid.STOPPED
    finally:
        del os.environ["ENDS"]
    grid = look(make)
    assert grid.in_a_row() == 0
    assert all(grid.state(cell(n)) == "complete" for n in "bcdefh")


def test_a_cell_past_its_time_is_stopped(alloc, monkeypatch):
    """Nobody is there: a hung cell would hold its GPU, and an alone
    one the whole stage."""
    monkeypatch.setattr(run_grid, "CELL_HOURS", 0.0)
    monkeypatch.setattr(run_grid, "START_HOURS", 1.0 / 3600)
    os.environ["ENDS"] = json.dumps({"a": {"sleep": 60}})
    try:
        make, launcher = alloc([cell("a"), cell("b")])
        started = time.monotonic()
        run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]
    assert time.monotonic() - started < 30
    grid = look(make)
    assert "interrupted" in grid.state(cell("a"))
    assert grid.state(cell("b")) == "complete"


def test_passed_over_cells_are_said_once(alloc, capsys):
    plan = [cell("a"), cell("p", paid=True), cell("b")]
    os.environ["ENDS"] = json.dumps({"a": {"sleep": 1.0}})
    try:
        make, launcher = alloc(plan, stage="v1")
        run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]
    assert capsys.readouterr().out.count("not run: p") == 1


def test_inside_an_allocation_only_the_scripts_yes_counts(
        tmp_path, monkeypatch):
    """--export=NONE loads the login profile: a yes in ~/.bashrc is no yes
    given at submission."""
    monkeypatch.setenv("GRID_SPEND_APPROVED", "v1:900")
    args = SimpleNamespace(where="allocation", approve=["core:10"])
    assert run_grid.given_approvals(args) == {"core": 10.0}
    args = SimpleNamespace(where="local", approve=["core:10"])
    assert run_grid.given_approvals(args) == {"v1": 900.0, "core": 10.0}


def test_a_submission_needs_a_stage_and_hands_on_the_users_word(tmp_path):
    site = tmp_path / "site.json"
    site.write_text(json.dumps(SITE))
    args = SimpleNamespace(
        role="grid", prefix="g1", stage=None, approve=[], only=None,
        users=None, free_only=False, probe=False, no_submit=True,
        rerun=["v1_qwen_inhouse_kernel_h0"],
        accept_lost=["v1_qwen_inhouse_kernel_h0:3"], site=site)
    with pytest.raises(run_grid.Stop, match="--stage"):
        run_grid.submit_allocation(tmp_path / "g", args,
                                   run_grid.load_site(site))
    args.stage = "v1"
    run_grid.submit_allocation(tmp_path / "g", args,
                               run_grid.load_site(site))
    (script,) = (tmp_path / "g" / "allocations").glob("job-*.sh")
    last = script.read_text().rstrip().splitlines()[-1]
    assert "--rerun v1_qwen_inhouse_kernel_h0" in last
    assert "--accept-lost v1_qwen_inhouse_kernel_h0:3" in last


def test_the_per_cell_mode_takes_a_site_without_a_time_limit(tmp_path):
    folder = tmp_path / "c"
    folder.mkdir()
    path = run_grid.Slurm(SITE, submit=False).script(folder, cell("a"))
    assert "--time" not in path.read_text()


def test_a_quota_path_that_is_not_there_is_refused(tmp_path):
    site = tmp_path / "site.json"
    site.write_text(json.dumps({**SITE, "quota": [
        {"path": str(tmp_path / "NETID"), "budget_bytes": 10}]}))
    with pytest.raises(run_grid.Stop, match="NETID.*not there"):
        run_grid.load_site(site, check_paths=True)


def test_gpus_nvidia_smi_lists_but_slurm_does_not_name_are_refused(
        monkeypatch):
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1")
    listed = [{"index": "4", "uuid": "GPU-e"}, {"index": "5", "uuid": "GPU-f"}]
    with pytest.raises(run_grid.Stop, match="cannot tell"):
        run_grid.allocation_gpus(lambda: [], raw=lambda: listed)


def test_the_send_back_commands_leave_the_stores_out(tmp_path):
    """GNU tar takes --exclude only before what it archives."""
    text = (ROOT / "docs" / "FULL_GRID.md").read_text()
    section = text[text.index("### On iLab: one job"):]
    section = section[:section.index("### What the pre-registration")]
    flat = " ".join(section.replace("\\\n", " ").split())
    commands = [part.split("`")[0].split(" from ")[0]
                for part in flat.split("tar czf")[1:]]
    assert len(commands) == 3
    for line in commands:
        assert line.index("--exclude") < line.index("allocations/")


# -- the verify pass's ---------------------------------------------------------

def test_a_key_found_at_the_end_ends_the_job_stopped(alloc):
    key = "-".join(["not", "a", "key"] * 2)
    os.environ["ENDS"] = json.dumps({})
    script = run_grid.JOB
    script.write_text(script.read_text() + f"print({key!r})\n")
    try:
        make, launcher = alloc([cell("a")])
        real = make

        def keyed():
            grid = real()
            grid.secrets = [key]
            return grid

        with pytest.raises(run_grid.Stop, match="the key is in") as stop:
            run_grid.allocate(keyed, launcher)
        assert stop.value.status == run_grid.STOPPED
    finally:
        del os.environ["ENDS"]


def test_a_cell_that_will_not_stop_is_killed(alloc, monkeypatch):
    monkeypatch.setattr(run_grid, "CELL_HOURS", 0.0)
    monkeypatch.setattr(run_grid, "START_HOURS", 1.0 / 3600)
    monkeypatch.setattr(run_grid, "KILL_SECONDS", 1.0)
    script = run_grid.JOB
    script.write_text("import signal\nsignal.signal(signal.SIGTERM, "
                      "signal.SIG_IGN)\n" + script.read_text())
    os.environ["ENDS"] = json.dumps({"a": {"sleep": 120}})
    try:
        make, launcher = alloc([cell("a")])
        started = time.monotonic()
        run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]
    assert time.monotonic() - started < 40


def test_the_deadline_follows_the_sites_speed(alloc):
    make, launcher = alloc([cell("a")], site={"time_factor": 3.0})
    folder = alloc.root / "x"
    folder.mkdir(parents=True)
    launcher.start(folder, {**cell("a"), "seconds": 3600.0, "users": 1})
    expected = 3 * 3600 * (run_grid.CELL_HOURS + run_grid.START_HOURS)
    assert abs(launcher.deadline[folder] - time.time() - expected) < 60
    launcher.stop()


def test_results_under_no_quota_are_refused(tmp_path):
    """The link to the users folder forgotten: the grid would fill the
    home quota while the users one measures nothing."""
    (tmp_path / "users").mkdir()
    site = {**SITE, "quota": [{"path": str(tmp_path / "users"),
                               "budget_bytes": 10}]}
    with pytest.raises(run_grid.Stop, match="under no quota"):
        run_grid.check_quota_root(tmp_path / "home" / "grid", site)
    run_grid.check_quota_root(tmp_path / "users" / "grid", site)
    run_grid.check_quota_root(tmp_path / "x", {**SITE, "quota": []})


@pytest.mark.parametrize("factor", [0, -1, 0.3, 0.99])
def test_a_time_factor_under_one_is_refused(tmp_path, factor):
    """0.3, meant as "30% slower", would cut every paid cell after it
    spent."""
    site = tmp_path / "site.json"
    site.write_text(json.dumps({**SITE, "time_factor": factor}))
    with pytest.raises(run_grid.Stop, match="time_factor"):
        run_grid.load_site(site)


# -- what the mutation run left open ------------------------------------------

def test_what_ran_beside_a_cell_from_the_timeline(alloc):
    """b overlapped a for 2 s of its 10; c came after a; d ran beside
    both; the probe is no cell."""
    make, launcher = alloc([cell("a")])
    grid = make()
    grid.root.mkdir(parents=True)
    rows = [("A", "a", 100, 110), ("B", "b", 108, 120), ("C", "c", 110, 115),
            ("D", "d", 90, 130), ("P", "probe", 100, 130)]
    with open(grid.root / "timeline.jsonl", "w") as handle:
        for run_id, name, start, end in rows:
            handle.write(json.dumps({"run_id": run_id, "cell": name,
                                     "start": start}) + "\n")
            handle.write(json.dumps({"run_id": run_id, "end": end,
                                     "cell": name}) + "\n")
    folder = grid.root / "f"
    folder.mkdir()
    (folder / "job.json").write_text(json.dumps({"run_id": "A"}))
    grid.note_concurrency(cell("a"), folder)
    found = json.loads((folder / "concurrency.json").read_text())
    assert found["beside"] == ["b", "d"] and found["beside_max"] == 2
    assert found["seconds"] == 10.0


def test_every_cells_end_is_in_the_timeline(alloc):
    """Failed ones too: their span is not the time until it was asked."""
    os.environ["ENDS"] = json.dumps({"b": {"end": "failed", "why": ["x"]}})
    try:
        make, launcher = alloc([cell("a"), cell("b")])
        run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]
    rows = [json.loads(line) for line in
            (alloc.root / "timeline.jsonl").read_text().splitlines()]
    for name in ("a", "b"):
        assert [r for r in rows if r["cell"] == name and "end" in r]


def test_a_rerun_cut_off_by_the_allocation_runs_again_by_itself(alloc):
    """It was set aside and given a word; the allocation ended under it:
    the word is not used up by nothing."""
    plan = [cell("a"), cell("b")]
    make, launcher = alloc(plan, only=["a"])
    run_grid.allocate(make, launcher)
    lost_in(alloc.root, "b", "A1")
    note = alloc.root / "aside" / "b.json"
    note.parent.mkdir(exist_ok=True)
    note.write_text(json.dumps({"why": ["x"]}))
    make, launcher = alloc(plan, allocation="A2")
    assert run_grid.allocate(make, launcher) == run_grid.DONE


def test_after_a_drain_the_finished_cells_are_taken_in(alloc):
    plan = [cell(n, paid=True) for n in "ab"]
    os.environ["ENDS"] = json.dumps({
        "a": {"end": "failed", "why": ["stopped at the ceiling"],
              "ceiling": True, "sleep": 0.1}, "b": {"sleep": 1.0}})
    try:
        make, launcher = alloc(plan, approved={"v1": 0.8})
        run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]
    assert (alloc.root / "cells/b/concurrency.json").exists()


def test_a_key_left_by_the_last_job_stops_the_next_at_its_start(alloc):
    key = "-".join(["not", "a", "key"] * 2)
    make, launcher = alloc([cell("a")])
    (alloc.root / "allocations").mkdir(parents=True)
    (alloc.root / "allocations" / "slurm-6.out").write_text(key)
    real = make

    def keyed():
        grid = real()
        grid.secrets = [key]
        return grid

    with pytest.raises(run_grid.Stop, match="slurm-6.out"):
        run_grid.allocate(keyed, launcher)
    assert not (alloc.root / "cells").exists()


def test_the_quota_is_watched_while_cells_run(alloc, tmp_path, monkeypatch):
    """A cell that writes more than its kind did before."""
    monkeypatch.setattr(run_grid, "QUOTA_SECONDS", 0.0)
    script = run_grid.JOB
    script.write_text(script.read_text().replace(
        "time.sleep(how.pop", "open(folder + '/big', 'wb').write("
        "bytes(how.pop('grow', 0)))\ntime.sleep(how.pop", 1))
    os.environ["ENDS"] = json.dumps({"a": {"grow": 5_000_000,
                                           "sleep": 5}})
    try:
        make, launcher = alloc([cell("a")], site={
            "quota": [{"path": str(tmp_path),
                       "budget_bytes": 2_000_000}],
            "cell_bytes_guess": 1000})
        with pytest.raises(run_grid.Stop, match="over its"):
            run_grid.allocate(make, launcher)
    finally:
        del os.environ["ENDS"]


def test_a_killed_jobs_children_are_ended(alloc):
    """A job killed outright (past its time, out of memory) leaves its
    harness: it would go on spending."""
    script = run_grid.JOB
    child = alloc.root.parent / "child"
    script.write_text(
        "import json, os, signal, subprocess, sys\n"
        "p = subprocess.Popen(['bash', '-c', 'sleep 60; : run_evaluation'],"
        " start_new_session=True)\n"
        f"open({str(child)!r}, 'w').write(str(p.pid))\n"
        "open(sys.argv[1] + '/pids.json', 'w').write(json.dumps([p.pid]))\n"
        "if 'probe' not in sys.argv[1]:\n"
        "    os.kill(os.getpid(), signal.SIGKILL)\n" + script.read_text())
    make, launcher = alloc([cell("a")])
    run_grid.allocate(make, launcher)
    pid = int(child.read_text())
    assert not run_grid._is_ours(pid)


def test_one_allocation_at_a_time_and_its_failures(tmp_path, monkeypatch):
    site = tmp_path / "site.json"
    site.write_text(json.dumps(SITE))
    tools = tmp_path / "bin"
    tools.mkdir()
    root = tmp_path / "g"
    for name, text in (("squeue", f"echo {run_grid.allocation_name(root)}"),
                       ("sbatch", "echo refused >&2; exit 1")):
        (tools / name).write_text(f"#!/bin/bash\n{text}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    args = SimpleNamespace(
        role="check", prefix="p", stage=None, approve=[], only=None,
        users=None, free_only=False, probe=True, no_submit=False,
        rerun=None, accept_lost=None, site=site)
    with pytest.raises(run_grid.Stop, match="one at a time"):
        run_grid.submit_allocation(root, args, run_grid.load_site(site))
    (tools / "squeue").write_text("#!/bin/bash\n")
    with pytest.raises(run_grid.Stop, match="sbatch: refused"):
        run_grid.submit_allocation(root, args, run_grid.load_site(site))
    (script,) = (root / "allocations").glob("job-*.sh")
    assert "--probe" in script.read_text().splitlines()[-1]


def test_a_ports_claim_is_read_from_this_try_on(tmp_path):
    import grid_services

    log = tmp_path / "x.log"
    log.write_text("Listening on 127.0.0.1:5000\n")
    since = log.stat().st_size
    assert not grid_services.owns(log, 5000, since)
    with open(log, "a") as handle:
        handle.write("Listening on 127.0.0.1:5001\n")
    assert grid_services.owns(log, 5001, since)
    assert not grid_services.owns(tmp_path / "gone.log", 5001, 0)


# -- Subtask 23c: what the first real jobs on iLab showed ---------------------

def test_the_example_site_names_no_cpu_count(tmp_path):
    """iLab refuses a job that names a CPU count ("Please do not specify
    the number of CPUs"): the example site asks for none, and a site
    without ``cpus`` writes no such line. A site that names one still
    gets it (another cluster's)."""
    example = ROOT / "scripts" / "grid_site.example.json"
    site = run_grid.load_site(example)
    assert "cpus" not in site["slurm"]
    assert "CPU" in json.loads(example.read_text())["_"]
    one = cell("a")
    folder = tmp_path / "cells" / "a"
    folder.mkdir(parents=True)
    scripts = [
        run_grid.allocation_script(tmp_path / "g", example, site, [
            "--role", "check", "--prefix", "p", "--probe"]),
        run_grid.Slurm(site).script(folder, one)]
    for path in scripts:
        assert "cpus-per-task" not in path.read_text()
    named = {**site, "slurm": {**site["slurm"], "cpus": 4}}
    assert "#SBATCH --cpus-per-task=4" in run_grid.Slurm(named).script(
        folder, one).read_text()


@pytest.mark.parametrize("printed", [
    "", "Please do not specify the number of CPUs"])
def test_a_rejected_allocation_is_not_taken_for_a_job(
        tmp_path, monkeypatch, capsys, printed):
    """iLab's sbatch is a wrapper that exits 0 when it rejects a job: a
    submission is made only when a job id was read."""
    site = tmp_path / "site.json"
    site.write_text(json.dumps(SITE))
    tools = tmp_path / "bin"
    tools.mkdir()
    for name, text in (("squeue", ""), ("sbatch", f"echo '{printed}'")):
        (tools / name).write_text(f"#!/bin/bash\n{text}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    args = SimpleNamespace(
        role="check", prefix="p", stage=None, approve=[], only=None,
        users=None, free_only=False, probe=True, no_submit=False,
        rerun=None, accept_lost=None, site=site)
    with pytest.raises(run_grid.Stop, match="no job id") as stop:
        run_grid.submit_allocation(tmp_path / "g", args,
                                   run_grid.load_site(site))
    assert (printed or "(it printed nothing)") in str(stop.value)
    assert "squeue --me" in str(stop.value)
    assert "submitted" not in capsys.readouterr().out
    # What sbatch --parsable prints is taken: N, or N;cluster, alone on
    # its line, after any banner a wrapper adds.
    for said in ("2067286", "2067286;cluster", "a banner\n2067286"):
        (tools / "sbatch").write_text(
            f"#!/bin/bash\nprintf '{said}\\n'\n")
        assert run_grid.submit_allocation(
            tmp_path / "g", args, run_grid.load_site(site)) == run_grid.DONE
        assert "as job 2067286:" in capsys.readouterr().out

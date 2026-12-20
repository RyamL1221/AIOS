"""The full grid's driver (scripts/run_grid.py; NeurIPS Subtask 23a,
docs/FULL_GRID.md, "Build order" and "On iLab"): which job runs next,
locally or through Slurm, what a finished cell is, and the money. The
jobs themselves are fakes here (test_grid_job.py); ``sbatch`` and
``squeue`` are small scripts; git is real."""
import json
import os
import re
import signal
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import grid_job  # noqa: E402
import run_grid  # noqa: E402

needs_cerebrum = pytest.mark.skipif(
    not (ROOT.parent / "Cerebrum" / "benchmarks").exists(),
    reason="needs the Cerebrum checkout beside AIOS")
pytestmark = needs_cerebrum
PROBE = {"hardware": {"kind": {"platform": "p", "gpu": "g"}},
         "server": {"version": "0.40.16", "digests": {"m": "a"}},
         "runners": {"m": {"batch": "512", "context": "1"}}}
FAILED_TRIAL = ["STOPPED AT A FAILED TRIAL: user 1 failed: boom"]


def cell(name, stage="v1", paid=False):
    return {"name": name, "stage": stage, "block": stage, "paid": paid,
            "users": 2, "method": "kernel_shared", "locus": "kernel",
            "model": "qwen", "backend": "inhouse", "local_models": ["m"],
            "rate_usd": 0.1, "seconds": 1.0,
            "mode": ["--provider", "in-house"],
            "harness": ["--no-judge", "--assistant-model", "m:ollama"],
            "sha256": f"sha-{name}"}


CLOCK = iter(range(10 ** 6))


def finish(folder, end="complete", spend=None, **verdict):
    """What a job leaves in its folder."""
    at = f"2026-12-13T{next(CLOCK):08d}"
    job = json.loads((folder / "job.json").read_text())
    if job["role"] == "probe":
        (folder / "probe.json").write_text(json.dumps(PROBE))
        return
    if spend is not None:
        (folder / "spend.jsonl").write_text(json.dumps(
            {"run_id": job["run_id"], "usd": spend}) + "\n")
    (folder / "job.out").write_text("")
    if end == "complete":
        results = folder / "results_kernel_shared.json"
        results.write_text("{}")
        one = job["cell"]
        (folder / "cell.json").write_text(json.dumps({
            "role": job["role"], "name": one["name"],
            "sha256": one["sha256"], "users": one["users"],
            "commits": job["commits"], "driver": job["driver"],
            "lost": job["lost"], "ended_at": at, "results": run_grid.sha256(results)}))
    elif end == "refused":
        (folder / "refused.json").write_text(json.dumps(verdict))
    elif end == "failed":
        (folder / "cell_failed.json").write_text(json.dumps(
            {"stop": False, "ceiling": False, "ended_at": at, **verdict}))


class FakeLocal:
    """Runs a job at once: ``ends[name]`` is what becomes of it."""

    name, parallel, paid_parallel = "local", 1, 1

    def __init__(self, ends=None, alive=()):
        self.ends, self.ran, self.jobs = ends or {}, [], {}
        self.alive = set(alive)

    def start(self, folder, one):
        job = json.loads((folder / "job.json").read_text())
        if job["role"] != "probe":
            self.ran.append(one["name"])
            self.jobs[one["name"]] = job
        (folder / "submitted.json").write_text('{"pid": 0}')
        finish(folder, **self.ends.get(one["name"], {}))

    def running(self, folders):
        return {f for f in folders if f.name in self.alive}

    def stop(self):
        pass


@pytest.fixture
def grid(tmp_path, monkeypatch):
    """``make(plan, **options)``: a Grid over one folder."""
    real = run_grid.same_code
    monkeypatch.setattr(run_grid, "same_code", lambda commits, where=None:
                        real(commits, where) if where else [])
    monkeypatch.setattr(run_grid, "git", lambda repo, *a: SimpleNamespace(
        returncode=0, stdout="c0\n"))
    monkeypatch.setattr(grid_job, "git", lambda repo, *a: SimpleNamespace(
        returncode=0, stdout="c0\n"))

    def make(plan, launcher=None, ends=None, **options):
        options.setdefault("approved", {})
        options.setdefault("role", "grid")
        options.setdefault("prefix", "p")
        return run_grid.Grid(
            tmp_path / "root", plan=plan, site=run_grid.LOCAL_SITE,
            launcher=launcher or FakeLocal(ends), **options)

    make.root = tmp_path / "root"
    return make


def test_a_finished_cell_is_not_run_again(grid):
    plan = [cell("a"), cell("b")]
    first = grid(plan)
    assert first.run() == run_grid.DONE
    assert first.launcher.ran == ["a", "b"]
    again = grid(plan)
    assert again.run() == run_grid.DONE and again.launcher.ran == []


def test_a_job_holds_everything_it_needs(grid):
    made = grid([cell("a")])
    made.run()
    job = made.launcher.jobs["a"]
    assert job["cell"] == cell("a") and job["role"] == "grid"
    assert job["expected"] == {"kind": PROBE["hardware"]["kind"],
                               "server": PROBE["server"],
                               "runners": PROBE["runners"]}
    assert job["commits"] == job["driver"] == {"harness": "c0",
                                               "kernel": "c0"}
    assert job["run_id"].startswith("p-") \
        and job["run_id"].endswith("--a")
    assert job["models"] == ["m:ollama"] and job["local_models"] == ["m"]
    assert job["cap_usd"] is None and job["where"] == "local"
    assert job["dry"] is False


def test_the_probe_asked_for_alone_tries_the_database_too(grid):
    """The first job on a new site: no free cell uses Neo4j, the paid ones
    do."""
    made = grid([cell("a")])
    made.root.mkdir()
    made.probe(graph=True)
    job = json.loads((grid.root / "probe/job.json").read_text())
    assert job["cell"]["backend"] == "graphiti"


def test_a_dry_runs_probe_is_a_dry_one(grid):
    grid([cell("a")], role="dry_run", users=2).run()
    job = json.loads((grid.root / "probe/job.json").read_text())
    assert job["role"] == "probe" and job["dry"] is True


def test_a_failed_cell_is_set_aside_and_waits_for_a_word(grid):
    plan = [cell("a"), cell("b")]
    first = grid(plan, ends={"a": dict(end="failed", why=["bad log"])})
    assert first.run() == run_grid.STOPPED
    assert first.launcher.ran == ["a", "b"]
    assert "bad log" in first.state(plan[0])
    assert not first.folder(plan[0]).exists()
    (aside,) = (grid.root / "set_aside").iterdir()
    assert (aside / "job.json").exists()
    again = grid(plan)
    assert again.run() == run_grid.STOPPED and again.launcher.ran == []
    allowed = grid(plan, rerun=["a"])
    assert allowed.run() == run_grid.DONE
    assert allowed.launcher.ran == ["a"]
    assert grid(plan).run() == run_grid.DONE


def test_two_cells_set_aside_in_a_row_stop_the_run(grid):
    bad = dict(end="failed", why=["x"])
    made = grid([cell("a"), cell("b"), cell("c")], ends={"a": bad,
                                                        "b": bad})
    with pytest.raises(run_grid.Stop, match="in a row"):
        made.run()
    assert made.launcher.ran == ["a", "b"]
    # Launched again, one more failure stops it; a finished cell ends the
    # count.
    with pytest.raises(run_grid.Stop, match="3 cells .* in a row"):
        grid([cell("a"), cell("b"), cell("c")], ends={"c": bad}).run()
    apart = grid([cell("a"), cell("b"), cell("c")], ends={"c": bad},
                 rerun=["a", "c"])
    assert apart.run() == run_grid.STOPPED
    assert apart.launcher.ran == ["a", "c"]


def test_what_would_spoil_the_next_cell_stops_the_run(grid):
    made = grid([cell("a"), cell("b")], ends={"a": dict(
        end="failed", why=["on battery"], stop=True)})
    with pytest.raises(run_grid.Stop, match="on battery"):
        made.run()
    assert made.launcher.ran == ["a"]
    assert "on battery" in made.state(cell("a"))


def test_a_job_that_refused_leaves_its_cell_as_it_was(grid):
    plan = [cell("a"), cell("b")]
    flat = {"a": dict(end="refused", why=["on battery"])}
    made = grid(plan, ends=flat)
    with pytest.raises(run_grid.Stop, match="did not start: on battery"):
        made.run()
    assert made.state(plan[0]) == "absent"
    assert grid(plan).run() == run_grid.DONE


@pytest.mark.parametrize("edited", [False, True])
def test_a_refused_rerun_leaves_the_cell_set_aside(grid, edited):
    """On battery the rerun does not start; the next launch must not run
    the cell by itself. The same for a finished cell whose results were
    changed since."""
    plan = [cell("a")]
    if edited:
        first = grid(plan)
        first.run()
        first.results(plan[0]).write_text('{"edited": 1}')
    else:
        grid(plan, ends={"a": dict(end="failed", why=["x"])}).run()
    with pytest.raises(run_grid.Stop, match="on battery"):
        grid(plan, rerun=["a"], ends={"a": dict(
            end="refused", why=["on battery"])}).run()
    again = grid(plan)
    assert again.run() == run_grid.STOPPED and again.launcher.ran == []
    assert grid(plan, rerun=["a"]).run() == run_grid.DONE


def test_an_interrupted_cell_runs_again_by_itself_once(grid):
    """A lost node, a time limit: a cell that meets it twice would meet
    it, and pay for it, every time."""
    plan = [cell("a")]
    cut = {"a": dict(end="interrupted")}
    with pytest.raises(run_grid.Stop, match="was interrupted"):
        grid(plan, ends=cut).run()
    second = grid(plan, ends=cut)
    with pytest.raises(run_grid.Stop, match="was interrupted"):
        second.run()
    assert second.launcher.ran == ["a"]
    third = grid(plan)
    assert third.run() == run_grid.STOPPED and third.launcher.ran == []
    assert "interrupted twice" in third.state(plan[0])
    assert grid(plan, rerun=["a"]).run() == run_grid.DONE


def test_a_complete_cell_is_only_itself(grid):
    """Its role, users, settings and commits, and the bytes that were
    checked."""
    plan = [cell("a")]
    made = grid(plan)
    made.run()
    assert made.state(plan[0]) == "complete"
    assert "sha256" in made.state({**plan[0], "sha256": "other"})
    assert "users" in made.state({**plan[0], "users": 3})
    mark = made.folder(plan[0]) / "cell.json"
    record = json.loads(mark.read_text())
    for key, value in (("role", "dry_run"), ("commits", {"harness": "x"}),
                       ("name", "b"), ("lost", [1])):
        mark.write_text(json.dumps({**record, key: value}))
        assert key in made.state(plan[0])
    mark.write_text(json.dumps(record))
    made.results(plan[0]).write_text('{"edited": 1}')
    assert "not those that were checked" in made.state(plan[0])


def test_no_cell_starts_once_the_driver_changed(grid, monkeypatch):
    """A fix committed during a cell is not the code this launch runs."""
    head = {"changed": 0}
    monkeypatch.setattr(grid_job, "git", lambda repo, *a: SimpleNamespace(
        returncode=head["changed"], stdout=""))
    launcher = FakeLocal()
    real = launcher.start

    def start(folder, one):
        real(folder, one)
        head["changed"] = int(one["name"] == "a")

    launcher.start = start
    with pytest.raises(run_grid.Stop, match="driver changed.*launch again"):
        grid([cell("a"), cell("b")], launcher).run()
    assert launcher.ran == ["a"]
    head["changed"] = 0
    assert grid([cell("a"), cell("b")]).run() == run_grid.DONE


def test_a_launch_names_one_driver_over_all_its_passes(monkeypatch,
                                                       tmp_path):
    """``--follow`` read the commit again at every pass, and named one it
    does not run."""
    made, commits = [], iter(["c0", "c1", "c2"])

    class FakeGrid:
        def __init__(self, *args, driver, **options):
            made.append(driver)
            self.rerun = set()

        def run(self):
            return (run_grid.UNFINISHED if len(made) < 3
                    else run_grid.DONE)

    FakeGrid.commits = staticmethod(lambda where: next(commits))
    monkeypatch.setattr(run_grid, "Grid", FakeGrid)
    for name in ("check_role", "preflight", "handle_signals"):
        monkeypatch.setattr(run_grid, name, lambda *a: None)
    monkeypatch.setattr(run_grid, "FOLLOW_SECONDS", 0)
    # The example's quota path is a placeholder: one that is there.
    site = tmp_path / "site.json"
    example = json.loads((ROOT / "scripts/grid_site.example.json"
                          ).read_text())
    site.write_text(json.dumps({**example, "quota": [
        {"path": str(tmp_path), "budget_bytes": 10 ** 9}]}))
    assert run_grid.main([
        "--role", "check", "--only", "v2_qwen_inhouse_kernel_h2",
        "--prefix", "p", "--root", str(tmp_path), "--where", "slurm",
        "--follow", "--site",
        str(site)]) == run_grid.DONE
    assert made == ["c0"] * 3


def test_an_earlier_launchs_job_is_not_run_beside(grid):
    grid([cell("a")]).run()
    with pytest.raises(run_grid.Stop, match="earlier launch"):
        grid([cell("a")], FakeLocal(alive=["a"])).run()


def test_a_job_killed_outright_leaves_nothing_running(tmp_path,
                                                      monkeypatch):
    """Its harness has a session of its own, and would go on spending
    beside the cell's next run."""
    monkeypatch.setattr(run_grid, "JOB", tmp_path / "job.py")
    (tmp_path / "job.py").write_text(
        "import json, os, signal, subprocess, sys\n"
        "p = subprocess.Popen(['bash', '-c', 'sleep 60; : run_evaluation'],"
        " start_new_session=True)\n"
        "open(sys.argv[1] + '/pids.json', 'w').write(json.dumps([p.pid]))\n"
        "os.kill(os.getpid(), signal.SIGKILL)\n")
    folder = tmp_path / "f"
    folder.mkdir()
    local = run_grid.Local()
    local.start(folder, cell("a"))
    (pid,) = json.loads((folder / "pids.json").read_text())
    assert not run_grid._is_ours(pid)
    # A driver killed too leaves the job's own number for the next one.
    assert json.loads((folder / "submitted.json").read_text())["pid"] > 1
    assert local.running([folder]) == set()


def test_what_ends_by_itself_meanwhile_is_no_error(tmp_path, monkeypatch):
    looks = iter([True, False, False, False])
    monkeypatch.setattr(run_grid, "_is_ours", lambda pid: next(looks))
    monkeypatch.setattr(run_grid, "_pids", lambda folder: [2 ** 22 - 1])
    monkeypatch.setattr(run_grid, "JOB", tmp_path / "gone.py")
    run_grid.Local().start(tmp_path, cell("a"))


def test_what_still_runs_is_told_by_its_command(tmp_path):
    local = run_grid.Local()
    for name, command in (
            ("job", ["bash", "-c", "sleep 60; : run_evaluation"]),
            # After a restart the number is another program's.
            ("other", ["sleep", "60"])):
        folder = tmp_path / name
        folder.mkdir()
        process = subprocess.Popen(command)
        try:
            (folder / "pids.json").write_text(json.dumps([process.pid]))
            assert local.running([folder]) == (
                {folder} if name == "job" else set())
        finally:
            process.kill()
            process.wait()


def test_one_launch_holds_the_folder_and_the_machine(tmp_path, monkeypatch):
    held = run_grid.hold(tmp_path / "r")
    with pytest.raises(run_grid.Stop, match="another launch"):
        run_grid.hold(tmp_path / "r")
    held.close()
    run_grid.hold(tmp_path / "r").close()
    monkeypatch.setattr(run_grid, "answers", lambda url: False)
    monkeypatch.setattr(run_grid.Local, "CLAIM",
                        run_grid.grid_job.grid_services.free_port())
    first, second = run_grid.Local(), run_grid.Local()
    first.claim()
    with pytest.raises(run_grid.Stop, match="holds this machine"):
        second.claim()
    first.claimed.close()
    run_grid.Local().claim()
    monkeypatch.setattr(run_grid, "answers", lambda url: True)
    with pytest.raises(run_grid.Stop, match="port 8000"):
        run_grid.Local().claim()


# -- a user given up ----------------------------------------------------------

def test_a_user_is_given_up_only_after_failing_and_on_a_word(grid):
    """The answers are greedy: the user would fail every time, and no
    cell could be judged."""
    plan = [cell("a")]
    assert grid(plan, ends={"a": dict(
        end="failed", why=FAILED_TRIAL)}).run() == run_grid.STOPPED
    for text in ("a:0", "a:x", "a"):
        with pytest.raises(run_grid.Stop, match="accept-lost|no such"):
            grid(plan, lost=[text]).run()
    made = grid(plan, lost=["a:1"])
    assert made.run() == run_grid.DONE
    assert made.launcher.jobs["a"]["lost"] == [1]
    assert grid(plan).run() == run_grid.DONE  # complete, and stays so


def test_a_rerun_of_no_cell_is_refused(grid):
    with pytest.raises(run_grid.Stop, match="no such cell"):
        grid([cell("a")], rerun=["b"]).run()


# -- money --------------------------------------------------------------------

def test_no_paid_cell_starts_without_the_users_yes(grid):
    plan = [cell("free"), cell("paid", paid=True), cell("after")]
    made = grid(plan)
    with pytest.raises(run_grid.Stop, match="not approved") as stop:
        made.run()
    assert stop.value.status == run_grid.NOT_APPROVED
    assert made.launcher.ran == ["free"]
    # A yes for another stage is none for this one.
    with pytest.raises(run_grid.Stop, match="not approved"):
        grid(plan, approved={"core": 500.0}).run()
    only = grid(plan, free_only=True)
    assert only.run() == run_grid.STOPPED
    assert only.launcher.ran == ["after"]
    paid = grid(plan, approved={"v1": 300.0})
    assert paid.run() == run_grid.DONE
    # Its own ceiling: twice its $0.20.
    assert paid.launcher.jobs["paid"]["cap_usd"] == 0.4


@pytest.mark.parametrize("text", ["v1", "v1:", "v1:all", "all:900", "v1:0",
                                  "v1:-5", "yes"])
def test_a_malformed_yes_is_refused(text):
    with pytest.raises(run_grid.Stop, match="STAGE:DOLLARS"):
        run_grid.approvals(text)
    assert run_grid.approvals("v1:300, core:320.5") == {
        "v1": 300.0, "core": 320.5}
    assert run_grid.approvals("") == {}


def test_a_cell_that_would_not_fit_does_not_start(grid):
    """Cut at the ceiling it would be paid for and thrown away. What the
    cells set aside spent counts too."""
    plan = [cell("a", paid=True), cell("b", paid=True),
            cell("c", "core", paid=True)]  # $0.20 each
    yes = {"v1": 0.45, "core": 1.0}
    made = grid(plan, approved=yes, ends={
        "a": dict(end="failed", why=["x"], spend=0.15),
        "b": dict(spend=0.12)})
    assert made.run() == run_grid.STOPPED
    assert made.launcher.jobs["b"]["cap_usd"] == 0.3  # what is left
    assert made.spent("v1") == pytest.approx(0.27)
    again = grid(plan, approved=yes, rerun=["a"])
    with pytest.raises(run_grid.Stop, match="higher ceiling") as stop:
        again.run()
    assert stop.value.status == run_grid.CEILING
    assert again.launcher.ran == []
    more = grid(plan, approved={"v1": 0.5, "core": 1.0}, rerun=["a"])
    assert more.run() == run_grid.DONE


def test_a_ledger_line_cut_short_is_booked(grid):
    """A job killed while it wrote: the driver read every line, and no
    launch got past this one."""
    plan = [cell("a", paid=True), cell("b", paid=True)]
    made = grid(plan, approved={"v1": 9.0})
    made.run()
    (made.folder(plan[0]) / "spend.jsonl").write_text(
        '{"run_id": "p-1--a", "usd": 0.05}\n{"run_')
    assert made.spent("v1") == pytest.approx(0.15)


def test_the_ceiling_ends_the_run_and_asks(grid):
    made = grid([cell("a", paid=True), cell("b", paid=True)],
                approved={"v1": 1.0}, ends={"a": dict(
                    end="failed", why=["stopped at the ceiling"],
                    ceiling=True, stop=False)})
    with pytest.raises(run_grid.Stop, match="ceiling.*ask") as stop:
        made.run()
    assert stop.value.status == run_grid.CEILING
    assert made.launcher.ran == ["a"]


def test_a_dry_run_names_no_paid_model():
    plan = run_grid.load_plan(users=2)
    assert len(plan) == 170
    for made in run_grid.dry(plan):
        assert "azure" not in " ".join(made["harness"] + made["mode"])


# -- what a folder is bound to ------------------------------------------------

@pytest.mark.parametrize("what, change", [
    ("role", dict(role="check")), ("users", dict(users=5)),
    ("plan", dict(plan=[{**cell("a"), "sha256": "z"}]))])
def test_another_grids_folder_is_refused(grid, what, change):
    grid([cell("a")]).run()
    with pytest.raises(run_grid.Stop, match=f"another {what}"):
        grid(change.pop("plan", [cell("a")]), **change).run()


def test_another_place_is_another_grid(grid):
    """The laptop's cells and iLab's are not compared."""
    grid([cell("a")]).run()
    other = FakeLocal()
    other.name = "slurm"
    with pytest.raises(run_grid.Stop, match="another where"):
        grid([cell("a")], other).run()


def test_the_probe_runs_once_and_must_pass(grid, monkeypatch):
    launcher, starts = FakeLocal(), []
    real = launcher.start

    def bad(folder, one):
        starts.append(one["name"])
        (folder / "cell_failed.json").write_text(json.dumps(
            {"why": ["no GPU"], "stop": True}))

    launcher.start = bad
    with pytest.raises(run_grid.Stop, match="the probe: no GPU"):
        grid([cell("a")], launcher).run()
    assert not (grid.root / "grid.json").exists()
    launcher.start = lambda f, one: starts.append(one["name"]) or real(
        f, one)
    assert grid([cell("a")], launcher).run() == run_grid.DONE
    assert starts == ["probe", "probe", "a"]
    assert grid([cell("a")], launcher).run() == run_grid.DONE
    assert starts == ["probe", "probe", "a"]


def test_changed_code_is_refused(grid, monkeypatch):
    grid([cell("a")]).run()
    monkeypatch.setattr(run_grid, "same_code", lambda commits, where=None: [
        "kernel"])
    with pytest.raises(run_grid.Stop, match="code the cells run on"):
        grid([cell("a")]).run()


def test_code_is_told_from_documents_with_real_git(tmp_path, monkeypatch):
    repo = tmp_path / "AIOS"
    for name in ("aios/a.py", "docs/b.md"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text("1\n")
    run = ["git", "-C", str(repo), "-c", "user.name=t", "-c",
           "user.email=t@t.example"]
    subprocess.run([*run, "init", "-q"], check=True)
    subprocess.run([*run, "add", "-A"], check=True)
    subprocess.run([*run, "commit", "-qm", "c"], check=True)
    monkeypatch.setattr(grid_job, "CODE", {
        "kernel": (repo, run_grid.CODE["kernel"][1])})
    commit = run_grid.git(repo, "rev-parse", "HEAD").stdout.strip()
    assert run_grid.same_code({"kernel": commit}) == []
    (repo / "docs/b.md").write_text("2\n")
    assert run_grid.same_code({"kernel": commit}) == []
    (repo / "aios/a.py").write_text("2\n")
    assert run_grid.same_code({"kernel": commit}) == ["kernel"]


# -- Slurm --------------------------------------------------------------------

SITE = {"ollama": {"binary": "o", "models": "m"},
        "neo4j": {"singularity": "n.sif"}, "env_file": "/k/grid.env",
        "scratch": "/tmp", "slurm": {
            "partition": "main", "gres": "gpu:a4000:1", "cpus": 4,
            "mem_gb": 32, "max_hours": 12, "max_jobs": 2,
            "max_paid_jobs": 1, "extra": ["--constraint=a4000"]}}


@pytest.fixture
def slurm(tmp_path, monkeypatch):
    """``sbatch`` and ``squeue`` as scripts over one file of job names;
    ``end(name, ...)`` ends a job."""
    tools, queue = tmp_path / "bin", tmp_path / "queue"
    tools.mkdir()
    queue.write_text("")
    for name, text in {
            "sbatch": f'sed -n "s/^#SBATCH --job-name=//p" "$2" >> {queue}; '
                      f'env > {tmp_path}/env; echo "$(wc -l < {queue})"',
            "squeue": f"cat {queue}"}.items():
        (tools / name).write_text(f"#!/bin/bash\n{text}\n")
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")

    def end(root, name, **how):
        left = queue.read_text().split()
        left.remove(f"grid-{name}")
        queue.write_text("".join(f"{x}\n" for x in left))
        finish(root / ("probe" if name == "probe" else f"cells/{name}"),
               **how)

    return SimpleNamespace(queue=queue, end=end, tools=tools,
                           site=lambda **o: {**SITE, "slurm": {
                               **SITE["slurm"], **o}})


def submit(grid, plan, site, **options):
    return grid(plan, run_grid.Slurm(site), **options)


def test_jobs_are_submitted_as_many_at_once_as_the_site_allows(grid, slurm):
    plan = [cell(n) for n in "abcd"]
    with pytest.raises(run_grid.Stop, match="probe") as stop:
        submit(grid, plan, SITE).run()
    assert stop.value.status == run_grid.UNFINISHED
    with pytest.raises(run_grid.Stop, match="probe is queued"):
        submit(grid, plan, SITE).run()
    slurm.end(grid.root, "probe")
    assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED
    assert slurm.queue.read_text().split() == ["grid-a", "grid-b"]
    # Nothing ended: nothing more is submitted, nothing twice.
    assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED
    assert slurm.queue.read_text().split() == ["grid-a", "grid-b"]
    slurm.end(grid.root, "b")
    assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED
    assert slurm.queue.read_text().split() == ["grid-a", "grid-c"]
    for name in "ac":
        slurm.end(grid.root, name)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "d")
    assert submit(grid, plan, SITE).run() == run_grid.DONE


def probed(grid, slurm, plan, site=SITE, **options):
    with pytest.raises(run_grid.Stop):
        submit(grid, plan, site, **options).run()
    slurm.end(grid.root, "probe")


def test_a_probe_that_failed_is_reported_and_not_repeated(grid, slurm):
    """Found by the dry run: each pass took the failed one away and
    submitted another, without end."""
    plan = [cell("a")]
    with pytest.raises(run_grid.Stop):
        submit(grid, plan, SITE).run()
    slurm.queue.write_text("")
    (grid.root / "probe/refused.json").write_text('{"why": ["no GPU"]}')
    with pytest.raises(run_grid.Stop, match="the probe: no GPU") as stop:
        submit(grid, plan, SITE).run()
    assert stop.value.status == run_grid.REFUSED
    assert slurm.queue.read_text() == ""
    with pytest.raises(run_grid.Stop) as stop:  # the next launch tries
        submit(grid, plan, SITE).run()
    assert stop.value.status == run_grid.UNFINISHED
    assert slurm.queue.read_text().split() == ["grid-probe"]


def test_a_verdict_counts_once_the_job_has_left_the_queue(grid, slurm):
    """It still packs its stores: the folder is not moved under it."""
    plan = [cell("a"), cell("b")]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    finish(grid.root / "cells/a", end="failed", why=["x"])
    made = submit(grid, plan, SITE)
    made.run()
    assert (made.folder(plan[0]) / "cell_failed.json").exists()
    slurm.end(grid.root, "a", end="failed", why=["x"])
    made.run()
    assert made.state(plan[0]) == "set aside: x"


def test_a_job_lost_by_its_node_runs_again_once(grid, slurm):
    plan = [cell("a")]
    probed(grid, slurm, plan)
    for _ in range(2):
        assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED
        slurm.end(grid.root, "a", end="lost")
    last = submit(grid, plan, SITE)
    assert last.run() == run_grid.STOPPED
    assert "interrupted twice" in last.state(plan[0])


def test_failures_in_a_row_are_counted_over_the_passes(grid, slurm):
    """One job ends between two passes: a fault every cell meets was paid
    for cell after cell."""
    plan = [cell(n) for n in "abcde"]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "a", end="failed", why=["x"])
    assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED
    slurm.end(grid.root, "b", end="failed", why=["x"])
    with pytest.raises(run_grid.Stop, match="in a row"):
        submit(grid, plan, SITE).run()
    assert slurm.queue.read_text().split() == ["grid-c"]
    # Looked at, and launched again: one more failure stops it again, a
    # finished cell ends the count.
    submit(grid, plan, SITE).run()
    assert slurm.queue.read_text().split() == ["grid-c", "grid-d"]
    slurm.end(grid.root, "c")
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "d", end="failed", why=["x"])
    assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED


def test_jobs_cut_short_one_after_another_stop_the_run(grid, slurm):
    """A time limit every cell overruns: each was paid for twice, and
    nothing stopped."""
    plan = [cell(n) for n in "abcd"]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "a", end="lost")
    slurm.end(grid.root, "b", end="lost")
    (grid.root / "cells/b/interrupted.json").write_text(
        '{"why": "SIGTERM", "at": "2999"}')
    with pytest.raises(run_grid.Stop, match="2 cells .* in a row"):
        submit(grid, plan, SITE).run()
    assert slurm.queue.read_text() == ""


def test_a_failed_probe_is_no_failed_cell(grid, slurm):
    """Its verdict was read as one, and had no time: the first cell that
    failed later ended the driver with an error."""
    plan = [cell("a"), cell("b")]
    with pytest.raises(run_grid.Stop):
        submit(grid, plan, SITE).run()
    slurm.queue.write_text("")
    (grid.root / "probe/cell_failed.json").write_text(
        '{"why": ["no Neo4j"], "stop": true}')
    with pytest.raises(run_grid.Stop, match="no Neo4j"):
        submit(grid, plan, SITE).run()
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "a", end="failed", why=["x"])
    assert submit(grid, plan, SITE).run() == run_grid.UNFINISHED


def test_a_word_is_not_used_up_by_a_job_that_never_ran(grid, slurm):
    plan = [cell("a")]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "a", end="failed", why=["x"])
    submit(grid, plan, SITE).run()
    working = (slurm.tools / "sbatch").read_text()
    (slurm.tools / "sbatch").write_text("#!/bin/bash\nexit 1\n")
    with pytest.raises(run_grid.Stop, match="sbatch"):
        submit(grid, plan, SITE, prefix="r", rerun=["a"]).run()
    (slurm.tools / "sbatch").write_text(working)
    submit(grid, plan, SITE, prefix="r", rerun=["a"]).run()
    assert slurm.queue.read_text().split() == ["grid-a"]
    # Cut short, it runs again by itself, as any cell, once.
    slurm.end(grid.root, "a", end="lost")
    submit(grid, plan, SITE).run()
    assert slurm.queue.read_text().split() == ["grid-a"]
    slurm.end(grid.root, "a", end="lost")
    assert submit(grid, plan, SITE, prefix="r", rerun=["a"]).run() \
        == run_grid.STOPPED


def test_a_folder_left_half_made_blocks_nothing(grid, slurm, monkeypatch):
    """A full disk, or a driver killed between two of its steps."""
    plan = [cell("a"), cell("b"), cell("c")]
    probed(grid, slurm, plan)
    (grid.root / "cells/a").mkdir(parents=True)  # no job.json yet
    submit(grid, plan, SITE).run()
    assert slurm.queue.read_text().split() == ["grid-a", "grid-b"]
    # Moved away, and not yet said why: why.json goes in before the move.
    slurm.end(grid.root, "a", end="lost")
    real = run_grid.shutil.move
    monkeypatch.setattr(run_grid.shutil, "move", lambda a, b: (
        real(a, b), (_ for _ in ()).throw(OSError(28, "full"))))
    with pytest.raises(OSError):
        submit(grid, plan, SITE).run()
    monkeypatch.undo()
    (moved,) = (grid.root / "set_aside").glob("a_*")
    assert json.loads((moved / "why.json").read_text()) == ["interrupted"]
    (moved / "why.json").unlink()  # one moved by hand
    monkeypatch.setattr(run_grid, "same_code", lambda *a, **k: [])
    made = submit(grid, plan, SITE)
    assert made.in_a_row() == 1 and made.interruptions(plan[0]) == 1


def test_a_probe_lost_by_its_node_is_not_repeated_by_itself(grid, slurm):
    plan = [cell("a")]
    with pytest.raises(run_grid.Stop):
        submit(grid, plan, SITE).run()
    slurm.queue.write_text("")
    with pytest.raises(run_grid.Stop, match="no verdict") as stop:
        submit(grid, plan, SITE).run()
    assert stop.value.status == run_grid.STOPPED
    assert slurm.queue.read_text() == ""


def test_one_word_reruns_a_cell_once(grid, slurm):
    """The same command is given again to take in what ended: it must not
    pay for the cell each time."""
    plan = [cell("a"), cell("b")]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "b")
    slurm.end(grid.root, "a", end="failed", why=["x"])
    for _ in range(2):
        submit(grid, plan, SITE, prefix="r1", rerun=["a"]).run()
        assert slurm.queue.read_text().split() == ["grid-a"]
    slurm.end(grid.root, "a", end="failed", why=["x"])
    for _ in range(2):
        submit(grid, plan, SITE, prefix="r1", rerun=["a"]).run()
    assert slurm.queue.read_text() == ""
    submit(grid, plan, SITE, prefix="r2", rerun=["a"]).run()
    assert slurm.queue.read_text().split() == ["grid-a"]


def test_a_user_is_not_given_up_under_a_running_job(grid, slurm):
    """The finished cell would be another's: its users differ."""
    plan = [cell("a")]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    slurm.end(grid.root, "a", end="failed", why=FAILED_TRIAL)
    submit(grid, plan, SITE).run()
    submit(grid, plan, SITE, rerun=["a"]).run()
    with pytest.raises(run_grid.Stop, match="runs or has ended"):
        submit(grid, plan, SITE, lost=["a:1"]).run()
    slurm.end(grid.root, "a", end="failed", why=FAILED_TRIAL)
    submit(grid, plan, SITE).run()
    for _ in range(2):  # said twice, it is said once
        assert submit(grid, plan, SITE, prefix="l1", lost=["a:1"]).run() \
            == run_grid.UNFINISHED


def test_slurm_takes_no_option_from_this_shell(grid, slurm, monkeypatch,
                                               tmp_path):
    """``SBATCH_*`` variables override the script's own lines."""
    for name in ("SBATCH_EXPORT", "SBATCH_REQUEUE", "SBATCH_JOB_NAME",
                 "SQUEUE_FORMAT", "SLURM_JOB_ID"):
        monkeypatch.setenv(name, "x")
    # Where the site's own configuration is.
    monkeypatch.setenv("SLURM_CONF", "/etc/slurm/slurm.conf")
    with pytest.raises(run_grid.Stop):
        submit(grid, [cell("a")], SITE).run()
    seen = (tmp_path / "env").read_text()
    assert "SBATCH_" not in seen and "SQUEUE_" not in seen \
        and "SLURM_JOB_ID" not in seen
    assert "SLURM_CONF=/etc/slurm/slurm.conf" in seen


def test_a_queue_that_does_not_answer_says_nothing_of_a_job(grid, slurm):
    plan = [cell("a")]
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    (slurm.tools / "squeue").write_text("#!/bin/bash\nexit 1\n")
    made = submit(grid, plan, SITE)
    with pytest.raises(run_grid.Stop, match="squeue"):
        made.run()
    assert (grid.root / "cells/a/job.json").exists()


def test_running_jobs_hold_their_part_of_the_ceiling(grid, slurm):
    """Three paid cells of $0.20 under a yes of $0.50: each may spend
    twice that, so the second waits for what the first really spent."""
    plan = [cell(n, paid=True) for n in "abc"]
    site, yes = slurm.site(max_jobs=3, max_paid_jobs=3), {"v1": 0.5}
    probed(grid, slurm, plan, site, approved=yes)
    assert submit(grid, plan, site, approved=yes).run() \
        == run_grid.UNFINISHED
    assert slurm.queue.read_text().split() == ["grid-a"]
    slurm.end(grid.root, "a", spend=0.1)
    submit(grid, plan, site, approved=yes).run()
    assert slurm.queue.read_text().split() == ["grid-b"]
    job = json.loads((grid.root / "cells/b/job.json").read_text())
    assert job["cap_usd"] == 0.4


def test_paid_jobs_have_a_limit_of_their_own(grid, slurm):
    plan = [cell("a", paid=True), cell("b", paid=True), cell("c")]
    yes = {"v1": 100.0}
    probed(grid, slurm, plan, approved=yes)
    submit(grid, plan, SITE, approved=yes).run()
    assert slurm.queue.read_text().split() == ["grid-a"]


def test_the_job_script(grid, slurm, monkeypatch):
    """No key, nothing of this shell's environment, the time and the GPU
    the site gives, and a signal before the limit."""
    monkeypatch.setenv("AZURE_API_KEY", "a-secret-of-this-shell")
    plan = [{**cell("a"), "users": 150, "seconds": 120.0}]  # 5 h
    probed(grid, slurm, plan)
    submit(grid, plan, SITE).run()
    folder = grid.root / "cells/a"
    text = (folder / "job.sh").read_text()
    options = [line[8:] for line in text.splitlines()
               if line.startswith("#SBATCH ")]
    assert "--export=NONE" in options and "--no-requeue" in options
    assert "--time=10:30:00" in options and "--mem=32G" in options
    assert "--signal=B:TERM@180" in options
    assert "--open-mode=append" in options
    assert "--gres=gpu:a4000:1" in options
    assert "--constraint=a4000" in options and "--partition=main" in options
    assert f"--output={folder}/job.out" in options
    assert text.rstrip().endswith(
        f"exec {run_grid.PYTHON} {run_grid.JOB} {folder}")
    for path in folder.iterdir():
        assert "a-secret-of-this-shell" not in path.read_text()
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    assert subprocess.run(["bash", "-n", str(folder / "job.sh")]
                          ).returncode == 0


def test_a_cell_longer_than_the_site_allows_is_refused(grid, slurm):
    plan = [{**cell("a"), "users": 150, "seconds": 120.0}]
    site = slurm.site(max_hours=8)
    probed(grid, slurm, plan, site)
    with pytest.raises(run_grid.Stop, match="asks for 10.5 h"):
        submit(grid, plan, site).run()
    assert slurm.queue.read_text() == ""


def test_scripts_can_be_written_and_not_submitted(grid, slurm, capsys):
    """Then submitted by hand, the job is found by its name."""
    plan = [cell("a")]
    probed(grid, slurm, plan)
    dry = lambda: grid(plan, run_grid.Slurm(SITE, submit=False))  # noqa
    dry().run()
    assert slurm.queue.read_text() == ""
    assert "not submitted: sbatch" in capsys.readouterr().out
    dry().run()  # never started: written again
    slurm.queue.write_text("grid-a\n")
    made = submit(grid, plan, SITE)
    assert made.run() == run_grid.UNFINISHED
    slurm.end(grid.root, "a")
    assert made.run() == run_grid.DONE


def test_the_example_site_is_a_site(tmp_path):
    example = ROOT / "scripts" / "grid_site.example.json"
    site = run_grid.load_site(example)
    assert "singularity" in site["neo4j"]
    for change, why in (
            ({"envfile": "x"}, "unknown key envfile"),
            ({"slurm": {**site["slurm"], "max_job": 1}}, "slurm.max_job"),
            ({"slurm": {k: v for k, v in site["slurm"].items()
                        if k != "max_hours"}}, "missing slurm.max_hours"),
            ({"slurm": {**site["slurm"], "max_jobs": "2"}}, "max_jobs is"),
            ({"slurm": {**site["slurm"], "extra": ["--a b"]}}, "extra")):
        path = tmp_path / "site.json"
        path.write_text(json.dumps({**site, **change}))
        with pytest.raises(run_grid.Stop, match=why):
            run_grid.load_site(path)


# -- the command line ---------------------------------------------------------

def launch(*args, **env):
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "run_grid.py"), *args],
        capture_output=True, text=True, timeout=120,
        env={**{k: v for k, v in os.environ.items()
                if k not in ("GRID_SPEND_APPROVED", "AIOS_NETWORK_GUARD",
                             "PYTHONPATH")}, **env})


def test_the_statement_comes_first_and_alone(tmp_path):
    done = launch("--role", "grid", "--statement", "--root",
                  str(tmp_path / "r"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "TOTAL: $1,130 and 258.3 h = 10.8 days" in done.stdout
    assert not (tmp_path / "r").exists()


@pytest.mark.parametrize("args, why", [
    (("--role", "dry_run", "--users", "2"), "network guard"),
    (("--role", "grid", "--users", "2"), "--users"),
    (("--role", "check"), "--only"),
    (("--role", "grid"), "has one folder"),
    (("--role", "check", "--only", "x", "--where", "slurm"),
     "tracked changes|go together"),
])
def test_a_role_without_what_it_needs_is_refused(tmp_path, args, why):
    done = launch(*args, "--prefix", "x", "--root", str(tmp_path / "r"))
    assert done.returncode == run_grid.REFUSED
    assert re.search(why, done.stdout) and "TOTAL" in done.stdout
    assert not (tmp_path / "r").exists()


@pytest.mark.parametrize("failing, why", [
    ("pytest", "Cerebrum copy is stale"),
    ("check_conflict_copies", "conflict copy")])
def test_a_stale_sdk_copy_or_a_conflict_copy_is_refused(monkeypatch,
                                                        failing, why):
    monkeypatch.setattr(run_grid.subprocess, "run", lambda c, **k: (
        SimpleNamespace(returncode=int(failing in " ".join(c)), stdout="")))
    with pytest.raises(run_grid.Stop, match=why):
        run_grid.preflight()


def test_the_grid_needs_its_pre_registration(monkeypatch):
    """No tag, no grid cell, on a clean tree too (Subtask 23a starts
    none)."""
    fake = lambda repo, *a: SimpleNamespace(  # noqa: E731
        returncode=1 if "rev-parse" in a else 0, stdout="")
    monkeypatch.setattr(run_grid, "git", fake)
    monkeypatch.setattr(grid_job, "git", fake)  # differs() (Subtask 23c)
    with pytest.raises(run_grid.Stop, match="pre-registration"):
        run_grid.check_role(SimpleNamespace(role="grid", users=None,
                                            only=None, root=None,
                                            probe=False))


# -- stopping -----------------------------------------------------------------

@pytest.mark.parametrize("ignored", [True, False])
def test_nohup_keeps_a_run_through_a_hang_up(ignored):
    """``nohup`` starts the driver with the hang-up ignored."""
    code = ("import sys, os, signal; sys.path.insert(0, 'scripts'); "
            "import run_grid; run_grid.handle_signals()\n"
            "try:\n    os.kill(os.getpid(), signal.SIGHUP); print('on')\n"
            "except KeyboardInterrupt: print('stopped')")
    done = subprocess.run(
        [sys.executable, "-c", code], cwd=ROOT, capture_output=True,
        text=True, preexec_fn=lambda: signal.signal(
            signal.SIGHUP,
            signal.SIG_IGN if ignored else signal.SIG_DFL))
    assert done.stdout.strip() == ("on" if ignored else "stopped")


def test_the_driver_may_be_mended_but_not_the_cells_code():
    """A fix to the driver must not orphan the cells already paid for.
    Before the first cell it is the tag's too."""
    paths = [p for _, found in run_grid.CODE.values() for p in found]
    driver = [p for _, found in run_grid.DRIVER.values() for p in found]
    assert "scripts/set_memory_mode.py" in paths and "cerebrum" in paths
    for path in driver:
        assert path not in paths
    assert ":(exclude)benchmarks/shared_memory/grid.py" in paths


def test_the_v1_driver_knows_the_150_user_schedule():
    """DATASET=users_v1 brings its own schedule, never pilot_v1's."""
    text = (ROOT / "scripts" / "run_pilot_v1_graphiti.sh").read_text()
    for dataset, schedule in (("pilot_v1", "pilot_v1_schedule"),
                              ("users_v1", "users_v1_schedule")):
        done = subprocess.run(
            ["bash", "-c", "\n".join(
                line for line in text.split("\n")
                if line.startswith(("DATASET=", "SCHEDULE=")))
             + '\necho "$DATASET $SCHEDULE"'],
            capture_output=True, text=True,
            env={"PATH": os.environ["PATH"], "DATASET": dataset})
        assert done.stdout.strip() == (
            f"{dataset} benchmarks/shared_memory/data/{schedule}.json")


# -- Subtask 23c: a recorded commit git cannot find, a rejected job ----------

def _one_commit_repo(tmp_path):
    repo = tmp_path / "AIOS"
    (repo / "aios").mkdir(parents=True)
    (repo / "aios" / "a.py").write_text("1\n")
    run = ["git", "-C", str(repo), "-c", "user.name=t", "-c",
           "user.email=t@t.example"]
    subprocess.run([*run, "init", "-q"], check=True)
    subprocess.run([*run, "add", "-A"], check=True)
    subprocess.run([*run, "commit", "-qm", "c"], check=True)
    return repo


def test_a_recorded_commit_not_in_the_clone_is_not_changed_code(
        tmp_path, monkeypatch):
    """git exits 128 for a commit it cannot find (a clone after the
    history rewrite of 2026-12-16): that is no answer, and never "the
    code changed"."""
    repo = _one_commit_repo(tmp_path)
    monkeypatch.setattr(grid_job, "CODE", {
        "kernel": (repo, run_grid.CODE["kernel"][1])})
    with pytest.raises(grid_job.GitFailed, match="COMMIT_MAP") as failed:
        run_grid.same_code({"kernel": "e24a9de" + "0" * 33})
    assert "not in" in str(failed.value)
    # Not a repository at all: git's own words, not the commit map.
    monkeypatch.setattr(grid_job, "CODE", {
        "kernel": (tmp_path / "plain", run_grid.CODE["kernel"][1])})
    (tmp_path / "plain").mkdir()
    with pytest.raises(grid_job.GitFailed, match="git") as failed:
        run_grid.same_code({"kernel": "e24a9de" + "0" * 33})
    assert "COMMIT_MAP" not in str(failed.value)


def test_a_folder_whose_commit_is_missing_is_refused_saying_so(
        grid, monkeypatch):
    grid([cell("a")]).run()

    def missing(commits, where=None):
        raise grid_job.GitFailed("kernel: e24a9de is not in this clone "
                                 "(docs/COMMIT_MAP.md)")

    monkeypatch.setattr(run_grid, "same_code", missing)
    with pytest.raises(run_grid.Stop, match="COMMIT_MAP") as stop:
        grid([cell("a")]).run()
    assert stop.value.status == run_grid.REFUSED
    assert "code the cells run on" not in str(stop.value)


def test_an_unreadable_commit_is_never_recorded(tmp_path):
    (tmp_path / "plain").mkdir()
    with pytest.raises(run_grid.Stop, match="commit") as stop:
        run_grid.Grid.commits({"kernel": (tmp_path / "plain", [])})
    assert stop.value.status == run_grid.REFUSED


def test_a_git_error_at_launch_is_not_called_tracked_changes(
        tmp_path, monkeypatch):
    (tmp_path / "plain").mkdir()
    monkeypatch.setattr(run_grid, "CODE", {
        "kernel": (tmp_path / "plain", ["aios"])})
    args = SimpleNamespace(role="check", only=["a"], probe=False,
                           users=None, root=None, stage=None)
    with pytest.raises(run_grid.Stop, match="git") as stop:
        run_grid.check_role(args)
    assert "tracked changes" not in str(stop.value)
    repo = _one_commit_repo(tmp_path)
    monkeypatch.setattr(run_grid, "CODE", {"kernel": (repo, ["aios"])})
    run_grid.check_role(args)
    (repo / "aios" / "a.py").write_text("2\n")
    with pytest.raises(run_grid.Stop, match="tracked changes"):
        run_grid.check_role(args)


@pytest.mark.parametrize("printed", [
    "", "Please do not specify the number of CPUs"])
def test_a_rejected_job_is_not_taken_for_a_submission(grid, slurm, printed):
    """iLab's sbatch exits 0 when it rejects a job: no job id, no
    submission; the driver stops and shows what sbatch printed."""
    (slurm.tools / "sbatch").write_text(f"#!/bin/bash\necho '{printed}'\n")
    with pytest.raises(run_grid.Stop, match="no job id") as stop:
        submit(grid, [cell("a")], SITE).run()
    assert (printed or "(it printed nothing)") in str(stop.value)
    assert not (grid.root / "probe" / "submitted.json").exists()


def test_a_git_error_reading_the_tag_is_not_a_missing_tag(monkeypatch):
    """The grid's launch: rev-parse exits 1 for a tag that is not there;
    any other exit is git failing (Subtask 23c)."""
    fake = lambda repo, *a: SimpleNamespace(  # noqa: E731
        returncode=128 if "rev-parse" in a else 0, stdout="",
        stderr="fatal: not a git repository")
    monkeypatch.setattr(run_grid, "git", fake)
    monkeypatch.setattr(grid_job, "git", fake)
    with pytest.raises(run_grid.Stop, match="rev-parse") as stop:
        run_grid.check_role(SimpleNamespace(role="grid", users=None,
                                            only=None, root=None,
                                            probe=False))
    assert "no tag" not in str(stop.value)
    assert stop.value.status == run_grid.REFUSED


def test_a_head_git_cannot_read_is_refused_even_with_output(tmp_path):
    """A repository with no commit: ``rev-parse HEAD`` exits 128 and
    still prints ``HEAD``. That is no commit (Subtask 23c's mutation)."""
    repo = tmp_path / "empty"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    with pytest.raises(run_grid.Stop, match="commit") as stop:
        run_grid.Grid.commits({"kernel": (repo, [])})
    assert stop.value.status == run_grid.REFUSED

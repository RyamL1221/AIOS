"""The full grid's driver and host checks (scripts/run_grid.py,
scripts/grid_host.py; NeurIPS Subtask 23a, docs/FULL_GRID.md, "Build
order", items 2 and 7 to 10; known issues 62, 63 and 66). The kernel, the
harness and the machine are fakes; the process groups and git are real."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import grid_host  # noqa: E402
import run_grid  # noqa: E402

DATA = Path(__file__).parent / "data"
BLOBS = {"2bada8a74506": "qwen2.5:7b", "ff1d1fc78170": "gemma2:9b",
         "970aa74c0a90": "nomic-embed-text:latest"}
EMBED = "nomic-embed-text:latest"


# -- the model server's log ---------------------------------------------------

def test_the_recorded_eviction_is_seen_in_the_servers_own_log():
    """2026-12-09 (known issue 63): another process's gemma2:9b evicted
    Qwen inside a cell, and nothing said so."""
    seen = grid_host.parse_log(
        (DATA / "ollama_eviction.log").read_text(), BLOBS)
    assert [load["model"] for load in seen["loads"]] == [
        "qwen2.5:7b", "gemma2:9b", EMBED]
    # It came back with another batch size than the 512 it left with.
    assert seen["loads"][0]["batch"] == "1024"
    assert seen["evictions"] >= 1
    assert seen["requests"]["/api/generate"] == 1
    assert seen["prompts"] == 1 and seen["restored"] == 0


def test_a_prompt_restored_whole_is_counted():
    text = (DATA / "ollama_restore.log").read_text()
    seen = grid_host.parse_log(text, BLOBS)
    assert (seen["prompts"], seen["restored"]) == (1, 1)
    # A shared prefix is no restore.
    partly = text.replace("cached n_tokens = 946", "cached n_tokens = 512")
    assert grid_host.parse_log(partly, BLOBS)["restored"] == 0


class FakeServer:
    """Ollama, with what it was asked."""

    def __init__(self, loaded=(), log="", version="0.40.16"):
        self.names, self.text, self.calls = list(loaded), log, []
        self._version, self.deaf = version, 0

    def version(self):
        return self._version

    def digests(self):
        return {"qwen2.5:7b": "a", EMBED: "b", "llama3.1:8b": "c"}

    def loaded(self):
        if self.deaf:
            self.deaf -= 1
            raise TimeoutError("timed out")
        return list(self.names)

    def unload(self, name):
        self.calls.append(("unload", name))
        self.names.remove(name)

    def load(self, name):
        self.calls.append(("load", name))
        self.names.append(name)

    def mark(self):
        return "prepare" if not self.names else 0

    def since(self, mark):
        seen = grid_host.parse_log(self.text, BLOBS)
        if mark == "prepare":
            seen["loads"] = [{"model": m, "batch": "512", "context": "1",
                              "load_mode": None} for m in self.names]
        return {"rotated": False, **seen}


class FakeMachine:
    """The laptop: on power, the lid open, awake."""

    def __init__(self, power="ac", lid=False):
        self.power, self.lid = power, lid
        real = grid_host.load_machine(
            ROOT.parent / "Cerebrum" / "benchmarks" / "shared_memory"
            / "machine.py")
        self.Watch = lambda: real.Watch(
            lambda: 0.0, lambda: 0.0, self.power_source, self.lid_closed)

    def power_source(self):
        return self.power

    def lid_closed(self):
        return self.lid


def host(server=None, machine=None, free=100.0):
    return grid_host.Host(
        server or FakeServer(), machine or FakeMachine(),
        disk=lambda where: SimpleNamespace(free=free * 1e9))


needs_cerebrum = pytest.mark.skipif(
    not (ROOT.parent / "Cerebrum" / "benchmarks").exists(),
    reason="needs the Cerebrum checkout beside AIOS")
pytestmark = needs_cerebrum


@pytest.mark.parametrize("change, known, why", [
    (dict(machine=dict(power="battery")), True, "on battery"),
    (dict(machine=dict(power=None)), False, "power source cannot be read"),
    (dict(machine=dict(lid=True)), True, "the lid is closed"),
    (dict(machine=dict(lid=None)), False, "the lid cannot be read"),
    (dict(server=FakeServer(["gemma2:9b"])), True, "gemma2:9b loaded"),
    (dict(free=19.9), True, "19.9 GB free")])
def test_what_stops_a_cell_from_starting(change, known, why):
    assert host().look([]) == ([], [])
    change = dict(change)
    if "machine" in change:
        change["machine"] = FakeMachine(**change["machine"])
    found, unread = host(**change).look(["qwen2.5:7b"])
    assert why in (found if known else unread)[0]
    assert not (unread if known else found)


def test_the_batch_size_is_asked_for_at_the_load(monkeypatch):
    """Ollama picks 512 or 1,024 from the free memory, and gave all of
    512, 1,024 and 512 in three loads in a row."""
    sent = []
    server = grid_host.Ollama()
    monkeypatch.setattr(server, "_call", lambda route, body=None, **k:
                        sent.append((route, body)) or {})
    server.load("qwen2.5:7b")
    assert sent == [("/api/generate", {
        "model": "qwen2.5:7b", "stream": False,
        "options": {"num_ctx": 16384, "num_batch": 512}})]


def test_a_load_the_log_does_not_show_is_no_load():
    server = FakeServer()
    server.since = lambda mark: {"rotated": False,
                                 **grid_host.parse_log("", {})}
    with pytest.raises(RuntimeError, match="no start of qwen2.5:7b"):
        host(server).prepare(["qwen2.5:7b"])


def test_a_cell_starts_on_an_empty_prompt_cache():
    """Every loaded model is stopped, its cache with it, then the cell's
    are started, the chat model last."""
    server = FakeServer(loaded=[EMBED, "qwen2.5:7b"])
    host(server).prepare(["qwen2.5:7b", EMBED])
    assert server.calls == [
        ("unload", EMBED), ("unload", "qwen2.5:7b"),
        ("load", EMBED), ("load", "qwen2.5:7b")]


def test_the_servers_work_after_a_cell():
    models = ["qwen2.5:7b", EMBED]
    bad = host(FakeServer(log=(DATA / "ollama_eviction.log").read_text()))
    runners = {"qwen2.5:7b": {"batch": "512"}, EMBED: {"batch": "2048"}}
    found = bad.after(0, models, 1, runners)["problems"]
    assert "qwen2.5:7b came back with batch 1024, not 512" in found
    assert "another client loaded gemma2:9b" in found
    assert any("evictions" in f for f in found)
    quiet = host(FakeServer(log=(DATA / "ollama_restore.log").read_text()))
    fine = quiet.after(0, models, 1, runners)
    assert fine["problems"] == [] and fine["restored"] == 1
    # Another client on the cell's own model: more chats than its kernel
    # made.
    assert quiet.after(0, models, 0, runners)["problems"] == [
        "1 chat requests served, 0 made by the cell's kernel"]


# -- the driver ---------------------------------------------------------------

def cell(name, stage="v1", paid=False, locus="kernel", block="v1",
         model="qwen2.5:7b"):
    return {"name": name, "stage": stage, "block": block, "paid": paid,
            "users": 2, "method": "kernel_shared", "locus": locus,
            "model": "qwen", "backend": "inhouse",
            "local_models": [m for m in (model, EMBED) if m],
            "rate_usd": 0.1,
            "seconds": 1.0, "mode": ["--provider", "in-house"],
            "harness": ["--no-judge", "--trials", "2"],
            "sha256": f"sha-{name}"}


class FakeProcesses:
    """Writes the cell's log and results as the kernel and harness do."""

    def __init__(self, status=0, log="", results=True, during=None,
                 harness_log=""):
        self.status, self.log, self.results = status, log, results
        self.harness_log = harness_log
        self.during, self.ran, self.running = during, [], []
        self.stopped = 0

    def kernel(self, log):
        self.kernel_log = log

    def harness(self, args, log, stores):
        self.ran.append(args)
        self.kernel_log.write_text(self.log)
        log.write_text(self.harness_log)
        out = Path(args[args.index("--output") + 1])
        if self.results:
            (out / "results_kernel_shared.json").write_text("{}")
        if self.during:
            self.during()
        return SimpleNamespace(
            pid=0, returncode=self.status,
            poll=lambda: None if self.during else self.status)

    def stop(self, process):
        self.stopped += 1

    def stop_all(self):
        self.stopped += 1


@pytest.fixture
def grid(tmp_path, monkeypatch):
    """``make(plan, **options)``: a Grid over one folder, in a tree of
    stubs; the checks of a results file pass unless ``why`` is set."""
    config = tmp_path / "config.yaml"
    config.write_text("memory: {}\n")
    monkeypatch.setattr(run_grid, "CONFIG", config)
    monkeypatch.setattr(run_grid, "BACKUP", tmp_path / "state" / "b.yaml")
    monkeypatch.setattr(run_grid, "LOCK", tmp_path / "state" / "lock")
    monkeypatch.setattr(run_grid, "_answers", lambda url: False)
    monkeypatch.setattr(run_grid, "WATCH_SECONDS", 0.0)
    real = run_grid.same_code
    monkeypatch.setattr(run_grid, "same_code", lambda commits, where=None:
                        real(commits, where) if where else [])
    monkeypatch.setattr(run_grid, "git", lambda repo, *a: SimpleNamespace(
        returncode=0, stdout="c0\n"))
    monkeypatch.setattr(run_grid.Grid, "set_mode",
                        lambda self, c: config.write_text("changed\n"))
    launches = iter(range(1, 100))

    def make(plan, why=(), processes=None, **options):
        monkeypatch.setattr(run_grid.Grid, "check_results",
                            lambda self, c: list(why))
        options.setdefault("host", host())
        options.setdefault("approved", {})
        options.setdefault("role", "grid")
        options.setdefault("prefix", f"p{next(launches)}")
        return run_grid.Grid(tmp_path / "root", plan=plan,
                             processes=processes or FakeProcesses(),
                             **options)

    make.config = config
    make.root = tmp_path / "root"
    return make


def test_a_finished_cell_is_not_run_again(grid):
    plan = [cell("a"), cell("b")]
    first = grid(plan)
    assert first.run() == run_grid.DONE
    assert len(first.processes.ran) == 2
    again = grid(plan)
    assert again.run() == run_grid.DONE and again.processes.ran == []
    assert grid.config.read_text() == "memory: {}\n"


@pytest.mark.parametrize("log, locus, block, why", [
    ("add_memory: agent=x", "native", "v2", "memory operations"),
    ("Stored conversation memory", "kernel", "v2", "chat turns stored")])
def test_a_failed_log_check_leaves_no_complete_cell(grid, log, locus, block,
                                                    why):
    """Known issue 66: its results are there and they pass; the cell is
    moved aside, and a relaunch neither skips it as done nor runs it
    again by itself."""
    plan = [cell("a", locus=locus, block=block)]
    first = grid(plan, processes=FakeProcesses(log=log))
    assert first.run() == run_grid.STOPPED
    assert why in first.state(plan[0])
    assert not first.folder(plan[0]).exists()
    (aside,) = (grid.root / "set_aside").iterdir()
    assert (aside / "results_kernel_shared.json").exists()
    again = grid(plan)
    assert again.run() == run_grid.STOPPED and again.processes.ran == []
    allowed = grid(plan, rerun=["a"])
    assert allowed.run() == run_grid.DONE and len(allowed.processes.ran) == 1


def test_a_chat_turn_is_v1s_to_store(grid):
    plan = [cell("a", block="v1")]
    made = grid(plan, processes=FakeProcesses(
        log="Stored conversation memory"))
    assert made.run() == run_grid.DONE


def test_results_that_are_not_the_cells_leave_it_aside(grid):
    made = grid([cell("a")], why=["2 trials, not users 0 to 1"])
    assert made.run() == run_grid.STOPPED
    assert "not users 0 to 1" in made.state(cell("a"))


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
                       ("name", "b")):
        mark.write_text(json.dumps({**record, key: value}))
        assert key in made.state(plan[0])
    mark.write_text(json.dumps(record))
    made.results(plan[0]).write_text('{"edited": 1}')
    assert "not those that were checked" in made.state(plan[0])


def test_an_interrupted_cell_runs_again_by_itself(grid):
    plan = [cell("a")]
    folder = grid.root / "cells" / "a"
    folder.mkdir(parents=True)
    (folder / "results_kernel_shared.json").write_text("half")
    made = grid(plan)
    assert made.state(plan[0]) == "interrupted"
    assert made.run() == run_grid.DONE and len(made.processes.ran) == 1
    (aside,) = (grid.root / "set_aside").iterdir()
    assert (aside / "results_kernel_shared.json").read_text() == "half"


def test_two_cells_set_aside_in_a_row_stop_the_run(grid):
    made = grid([cell("a"), cell("b"), cell("c")], why=["failed trials"])
    with pytest.raises(run_grid.Stop, match="in a row"):
        made.run()
    assert len(made.processes.ran) == 2


def test_a_spoiled_machine_ends_the_cell_and_the_run(grid):
    """The charger pulled out during a cell: the harness is stopped, the
    cell set aside, and the next one does not start."""
    laptop = FakeMachine()
    made = grid([cell("a"), cell("b")], host=host(machine=laptop),
                processes=FakeProcesses(
                    during=lambda: setattr(laptop, "power", "battery")))
    with pytest.raises(run_grid.Stop, match="on battery"):
        made.run()
    assert made.processes.stopped and len(made.processes.ran) == 1
    assert "on battery" in made.state(cell("a"))


def test_another_client_ends_the_cell_and_the_run(grid):
    server = FakeServer()
    made = grid([cell("a")], host=host(server), processes=FakeProcesses(
        during=lambda: server.names.append("gemma2:9b")))
    with pytest.raises(run_grid.Stop, match="gemma2:9b"):
        made.run()
    with pytest.raises(run_grid.Stop, match="no cell starts.*gemma2:9b"):
        grid([cell("a")], host=host(FakeServer(["gemma2:9b"])),
             rerun=["a"]).run()


REFUSED = "litellm.APIError: AzureException APIError - Forbidden"


@pytest.mark.parametrize("locus, logs", [
    ("kernel", dict(log=REFUSED)),
    # Agents that keep their own memory extract in the harness's process.
    ("native", dict(harness_log=REFUSED))])
def test_a_refused_model_call_stops_the_run(grid, locus, logs):
    made = grid([cell("a", locus=locus), cell("b")],
                processes=FakeProcesses(**logs))
    with pytest.raises(run_grid.Stop, match="refused or dropped"):
        made.run()
    assert len(made.processes.ran) == 1


def test_the_local_servers_own_error_stops_nothing(grid):
    """A Llama call once ended with Ollama's "token repeat limit
    reached": the writer asks again, and a trial it fails is a failed
    trial. It is counted."""
    plan = [cell("a")]
    made = grid(plan, processes=FakeProcesses(
        log="litellm.APIConnectionError: OllamaException - token repeat "
            "limit reached"))
    assert made.run() == run_grid.DONE
    record = json.loads((made.folder(plan[0]) / "cell.json").read_text())
    assert record["local_errors"] == 1


def test_the_recorded_traceback_of_one_stops_nothing():
    """2026-11-01: its source line "raise APIConnectionError(" names no
    server."""
    text = (DATA / "ollama_error_traceback.log").read_text()
    assert "raise APIConnectionError(" in text
    found = run_grid.log_problems(text, cell("a"))
    assert found["run"] == [] and found["local_errors"] >= 3
    azure = text.replace("OllamaException", "AzureException").replace(
        "ollama", "azure").replace("Ollama", "Azure")
    assert run_grid.log_problems(azure, cell("a"))["run"]


def test_a_cell_of_another_model_follows(grid):
    """The last cell's chat model is the grid's own, not another
    client's: 8 times in the decided order a GPT-4o or Llama cell follows
    a Qwen one, the first at the 19th cell."""
    server = FakeServer()
    plan = [cell("qwen"), cell("gpt4o", model=None),
            cell("llama", model="llama3.1:8b"), cell("again")]
    made = grid(plan, host=host(server))
    assert made.run() == run_grid.DONE
    assert len(made.processes.ran) == 4 and server.names == []
    # Left loaded by a launch that was killed, it stops nothing either.
    left = FakeServer(["qwen2.5:7b"])
    other = [cell("x", model=None), cell("y")]
    run_grid.shutil.rmtree(grid.root)
    assert grid(other, host=host(left)).run() == run_grid.DONE


def test_one_slow_answer_ends_no_cell(grid):
    """The driver looks tens of thousands of times in eleven days."""
    server, laptop = FakeServer(), FakeMachine()
    looks = iter(range(100))

    def during():
        server.deaf = run_grid.UNREAD - 1

    processes = FakeProcesses(during=during)
    harness = processes.harness

    def started(*args):
        process = harness(*args)
        process.poll = lambda: None if next(looks) < 20 else 0
        return process

    processes.harness = started
    made = grid([cell("a")], host=host(server, laptop), processes=processes)
    assert made.run() == run_grid.DONE
    # One that stays silent does end it.
    server.deaf, looks = 0, iter(range(100))
    processes.during = lambda: setattr(server, "deaf", 10 ** 6)
    made = grid([cell("b")], host=host(server, laptop), processes=processes)
    made.root = grid.root.with_name("other")
    with pytest.raises((run_grid.Stop, TimeoutError)):
        made.run()


def test_a_server_that_changed_under_a_cell_ends_the_run(grid):
    """Not only at the launch: the digests and the version are compared
    from cell to cell."""
    server = FakeServer()
    made = grid([cell("a"), cell("b")], host=host(server))
    real = made.processes.harness

    def updated(*args):
        server._version = "0.40.21"
        return real(*args)

    made.processes.harness = updated
    with pytest.raises(run_grid.Stop, match="server changed"):
        made.run()
    assert len(made.processes.ran) == 1


def test_a_server_gone_at_the_end_sets_the_cell_aside_with_its_reason(
        grid, monkeypatch):
    server = FakeServer()
    made = grid([cell("a")], host=host(server))
    made.freeze()

    def gone(*args, **kwargs):
        raise ConnectionRefusedError("refused")

    real = made.processes.harness

    def killed(*args):
        server.version = gone
        return real(*args)

    made.processes.harness = killed
    with pytest.raises(run_grid.Stop, match="does not answer"):
        made.run()
    assert "does not answer" in made.state(cell("a"))


def test_a_refused_rerun_leaves_the_cell_set_aside(grid):
    """On battery the rerun does not start; the next launch must not run
    the cell by itself."""
    plan = [cell("a")]
    grid(plan, why=["failed trials"]).run()
    flat = host(machine=FakeMachine(power="battery"))
    with pytest.raises(run_grid.Stop, match="on battery"):
        grid(plan, rerun=["a"], host=flat).run()
    again = grid(plan)
    assert again.run() == run_grid.STOPPED and again.processes.ran == []
    assert grid(plan, rerun=["a"]).run() == run_grid.DONE


def test_a_refused_rerun_of_an_edited_cell_leaves_it_set_aside(grid):
    """The same for a finished cell whose results were changed: it was
    moved away, and was then simply absent."""
    plan = [cell("a")]
    made = grid(plan)
    made.run()
    made.results(plan[0]).write_text('{"edited": 1}')
    flat = host(machine=FakeMachine(power="battery"))
    with pytest.raises(run_grid.Stop, match="on battery"):
        grid(plan, rerun=["a"], host=flat).run()
    again = grid(plan)
    assert again.run() == run_grid.STOPPED and again.processes.ran == []
    assert "not those that were checked" in again.state(plan[0])


def test_a_cell_records_the_driver_that_ran_it(grid, monkeypatch):
    """A fix committed during a cell is not the code this launch runs:
    the cell names the commit of the launch, and no other starts."""
    head = {"now": "c0", "changed": 0}
    monkeypatch.setattr(run_grid, "git", lambda repo, *a: SimpleNamespace(
        returncode=head["changed"] if a[0] == "diff" else 0,
        stdout=head["now"] + "\n"))
    processes = FakeProcesses()
    real = processes.harness

    def harness(*args):
        head.update(now="c1", changed=1)
        return real(*args)

    processes.harness = harness
    made = grid([cell("a"), cell("b")], processes=processes)
    with pytest.raises(run_grid.Stop, match="driver changed.*launch again"):
        made.run()
    assert len(processes.ran) == 1 and made.state(cell("a")) == "complete"
    record = json.loads((made.folder(cell("a")) / "cell.json").read_text())
    assert record["driver"] == {"harness": "c0", "kernel": "c0"}
    head["changed"] = 0
    after = grid([cell("a"), cell("b")])
    assert after.run() == run_grid.DONE
    record = json.loads((after.folder(cell("b")) / "cell.json").read_text())
    assert record["driver"] == {"harness": "c1", "kernel": "c1"}


def test_a_sleep_anywhere_in_a_cell_sets_it_aside(grid):
    """Between two trials too, which no trial's record shows."""
    laptop = FakeMachine()
    laptop.Watch = lambda: SimpleNamespace(
        stop=lambda: {"slept_seconds": 100.0})
    made = grid([cell("a")], host=host(machine=laptop))
    assert made.run() == run_grid.STOPPED
    assert "slept 100.0 s" in made.state(cell("a"))


def test_nothing_is_touched_beside_a_kernel_that_runs(grid, monkeypatch):
    server = FakeServer(["qwen2.5:7b"])
    monkeypatch.setattr(run_grid, "_answers", lambda url: True)
    with pytest.raises(run_grid.Stop, match="port 8000"):
        grid([cell("a")], host=host(server)).run()
    assert server.calls == [] and not run_grid.BACKUP.exists()


def test_one_launch_holds_the_machine(grid):
    held = run_grid.hold_lock()
    with pytest.raises(run_grid.Stop, match="another launch"):
        run_grid.hold_lock()
    held.close()
    run_grid.hold_lock().close()


# -- a user given up ----------------------------------------------------------

def test_a_user_is_given_up_only_after_failing_and_on_a_word(grid):
    """The answers are greedy: the user would fail every time, and no
    cell could be judged."""
    plan = [cell("a")]
    failed = FakeProcesses(
        status=run_grid.HARNESS_FAILED_TRIAL,
        harness_log="STOPPED AT A FAILED TRIAL: user 1 failed: boom")
    assert grid(plan, processes=failed).run() == run_grid.STOPPED
    for text in ("a:0", "a:x", "a"):
        with pytest.raises(run_grid.Stop, match="accept-lost|no such"):
            grid(plan, lost=[text]).run()
    made = grid(plan, lost=["a:1"])
    assert made.run() == run_grid.DONE
    (args,) = made.processes.ran
    assert args[args.index("--may-fail") + 1] == "1"
    record = json.loads((made.folder(plan[0]) / "cell.json").read_text())
    assert record["lost"] == [1]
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
    assert len(made.processes.ran) == 1  # the free one before it
    # A yes for another stage is none for this one.
    with pytest.raises(run_grid.Stop, match="not approved"):
        grid(plan, approved={"core": 500.0}).run()
    only = grid(plan, free_only=True)
    assert only.run() == run_grid.STOPPED
    assert len(only.processes.ran) == 1  # "after"
    paid = grid(plan, approved={"v1": 300.0})
    assert paid.run() == run_grid.DONE
    (args,) = paid.processes.ran
    assert args[args.index("--backend-ceiling") + 1] == "300.0"
    assert args[args.index("--ledger-scope") + 1] == "all"


@pytest.mark.parametrize("text", ["v1", "v1:", "v1:all", "all:900", "v1:0",
                                  "v1:-5", "yes"])
def test_a_malformed_yes_is_refused(text):
    with pytest.raises(run_grid.Stop, match="STAGE:DOLLARS"):
        run_grid.approvals(text)
    assert run_grid.approvals("v1:300, core:320.5") == {
        "v1": 300.0, "core": 320.5}
    assert run_grid.approvals("") == {}


def test_a_cell_that_would_not_fit_does_not_start(grid):
    """Cut at the ceiling it would be paid for and thrown away."""
    plan = [cell("a", paid=True), cell("b", paid=True)]  # $0.20 each
    made = grid(plan, approved={"v1": 0.3})
    made.root.mkdir(parents=True)
    made.ledger("v1").write_text('{"usd": 0.15}\n')
    with pytest.raises(run_grid.Stop, match="higher ceiling") as stop:
        made.run()
    assert stop.value.status == run_grid.CEILING
    assert made.processes.ran == []
    assert grid(plan, approved={"v1": 0.6}).run() == run_grid.DONE


def test_the_ceiling_ends_the_run_and_asks(grid):
    made = grid([cell("a", paid=True), cell("b", paid=True)],
                approved={"v1": 1.0}, processes=FakeProcesses(
                    status=run_grid.HARNESS_CEILING))
    with pytest.raises(run_grid.Stop, match="ceiling") as stop:
        made.run()
    assert stop.value.status == run_grid.CEILING
    assert len(made.processes.ran) == 1


def test_a_command_that_could_judge_is_refused(grid):
    for harness in (["--trials", "2"],
                    ["--no-judge", "--judge", "gpt-5.4"]):
        made = grid([{**cell("a"), "harness": harness}])
        with pytest.raises(run_grid.Stop, match="never judges"):
            made.run()
        assert made.processes.ran == []


def test_a_dry_run_names_no_paid_model():
    plan = run_grid.load_plan(users=2)
    assert len(plan) == 170
    for made in run_grid.dry(plan):
        assert "azure" not in " ".join(made["harness"] + made["mode"])


def test_every_cells_mode_is_one_the_config_takes(tmp_path):
    """``set_memory_mode.py`` on the example config, for each distinct
    kernel of the grid."""
    from scripts import set_memory_mode

    example = ROOT / "aios" / "config" / "config.yaml.example"
    modes = {tuple(c["mode"]) for c in run_grid.load_plan()}
    assert len(modes) > 15
    for mode in modes:
        path = tmp_path / "config.yaml"
        path.write_text(example.read_text())
        set_memory_mode.main([str(path), *mode])


# -- what a folder is bound to ------------------------------------------------

@pytest.mark.parametrize("what, change", [
    ("role", dict(role="check")),
    ("server", dict(host=host(FakeServer(version="0.40.21")))),
    ("users", dict(users=5))])
def test_another_grids_folder_is_refused(grid, what, change):
    grid([cell("a")]).run()
    with pytest.raises(run_grid.Stop, match=f"another {what}"):
        grid([cell("a"), cell("b")][:1], **change).run()


def test_a_changed_config_is_refused_and_a_killed_drivers_put_back(grid):
    grid([cell("a")]).run()
    grid.config.write_text("edited by hand\n")
    with pytest.raises(run_grid.Stop, match="another config"):
        grid([cell("a")]).run()
    # A killed launch left a cell's config in place, and the backup.
    run_grid.BACKUP.parent.mkdir(exist_ok=True)
    run_grid.BACKUP.write_text("memory: {}\n")
    assert grid([cell("a")]).run() == run_grid.DONE
    assert grid.config.read_text() == "memory: {}\n"


def test_a_batch_size_unlike_the_first_cells_stops_the_run(grid):
    made = grid([cell("a")])
    made.freeze()
    first = {"batch": "1024", "context": "16384", "load_mode": None}
    made.check_batch({"qwen2.5:7b": first})
    # How the weights are read is Ollama's choice, and recorded.
    made.check_batch({"qwen2.5:7b": {**first, "load_mode": "none"}})
    later = grid([cell("a")])
    later.freeze()
    with pytest.raises(run_grid.Stop, match="the first cell's with"):
        later.check_batch({"qwen2.5:7b": {**first, "batch": "512"}})


def test_a_launchs_prefix_is_used_once(grid):
    grid([cell("a")], prefix="g1").run()
    with pytest.raises(run_grid.Stop, match="known issue 36"):
        grid([cell("a")], prefix="g1").run()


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
    monkeypatch.setattr(run_grid, "CODE", {
        "kernel": (repo, run_grid.CODE["kernel"][1])})
    commit = run_grid.git(repo, "rev-parse", "HEAD").stdout.strip()
    assert run_grid.same_code({"kernel": commit}) == []
    (repo / "docs/b.md").write_text("2\n")
    assert run_grid.same_code({"kernel": commit}) == []
    (repo / "aios/a.py").write_text("2\n")
    assert run_grid.same_code({"kernel": commit}) == ["kernel"]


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
])
def test_a_role_without_what_it_needs_is_refused(tmp_path, args, why):
    done = launch(*args, "--prefix", "x", "--root", str(tmp_path / "r"))
    assert done.returncode == run_grid.REFUSED
    assert why in done.stdout and "TOTAL" in done.stdout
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
    monkeypatch.setattr(run_grid, "git", lambda repo, *a: SimpleNamespace(
        returncode=1 if "rev-parse" in a else 0, stdout=""))
    with pytest.raises(run_grid.Stop, match="pre-registration"):
        run_grid.check_role(SimpleNamespace(role="grid", users=None,
                                            only=None, root=None))


# -- stopping -----------------------------------------------------------------

def test_stopping_the_harness_stops_what_it_started(tmp_path):
    """Known issue 66: a stopped driver left its harness writing."""
    processes = run_grid.Processes(dry=False)
    child = tmp_path / "child"
    process = processes._start(
        ["bash", "-c", f"sleep 600 & echo $! > {child}; wait"], tmp_path,
        tmp_path / "log", dict(os.environ))
    deadline = time.monotonic() + 10
    while not (child.exists() and child.read_text().strip()) \
            and time.monotonic() < deadline:
        time.sleep(0.05)
    pid = int(child.read_text())
    processes.stop_all()
    assert process.returncode is not None and processes.running == []
    def alive():
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    for _ in range(100):
        if not alive():
            break
        time.sleep(0.05)
    assert not alive()


def test_an_earlier_launchs_processes_are_not_run_beside(grid):
    other = subprocess.Popen(["bash", "-c", "sleep 60; : run_evaluation"])
    try:
        grid.root.mkdir(parents=True)
        (grid.root / "running.json").write_text(json.dumps([other.pid]))
        with pytest.raises(run_grid.Stop, match="earlier launch"):
            grid([cell("a")])
    finally:
        other.send_signal(signal.SIGKILL)
        other.wait()
    # After a restart the number is another program's.
    program = subprocess.Popen(["sleep", "60"])
    try:
        (grid.root / "running.json").write_text(json.dumps([program.pid]))
        assert grid([cell("a")]).run() == run_grid.DONE
    finally:
        program.kill()
        program.wait()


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

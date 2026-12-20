"""One cell of the full grid as a job of its own (scripts/grid_job.py,
scripts/grid_host.py; NeurIPS Subtask 23a, docs/FULL_GRID.md, "Build
order" and "On iLab"; known issues 62, 63 and 66). The services, the
harness and the machine are fakes; what starts them for real is
test_grid_services.py."""
import json
import os
import signal
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
import grid_host  # noqa: E402
import grid_job  # noqa: E402
import grid_services  # noqa: E402

DATA = Path(__file__).parent / "data"
BLOBS = {"2bada8a74506": "qwen2.5:7b", "ff1d1fc78170": "gemma2:9b",
         "970aa74c0a90": "nomic-embed-text:latest"}
EMBED = "nomic-embed-text:latest"
CHAT = "qwen2.5:7b"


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
        self._version, self.deaf, self.half = version, 0, []
        self.url = "http://127.0.0.1:1"

    def version(self):
        return self._version

    def digests(self):
        return {"qwen2.5:7b": "a", EMBED: "b", "llama3.1:8b": "c"}

    def loaded(self):
        if self.deaf:
            self.deaf -= 1
            raise TimeoutError("timed out")
        return list(self.names)

    def partly(self):
        return list(self.half)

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


def host(server=None, machine=None, free=100.0, local=True, shared=()):
    return grid_host.Host(
        server or FakeServer(), local, [ROOT], machine or FakeMachine(),
        FakeServer(shared),
        disk=lambda where: SimpleNamespace(free=free * 1e9))


needs_cerebrum = pytest.mark.skipif(
    not (ROOT.parent / "Cerebrum" / "benchmarks").exists(),
    reason="needs the Cerebrum checkout beside AIOS")
pytestmark = needs_cerebrum


# -- the machine --------------------------------------------------------------

@pytest.mark.parametrize("change, known, why", [
    (dict(machine=dict(power="battery")), True, "on battery"),
    (dict(machine=dict(power=None)), False, "power source cannot be read"),
    (dict(machine=dict(lid=True)), True, "the lid is closed"),
    (dict(machine=dict(lid=None)), False, "the lid cannot be read"),
    (dict(server=FakeServer(["gemma2:9b"])), True, "gemma2:9b loaded"),
    # The laptop's app: another program on the same GPU.
    (dict(shared=["qwen2.5:7b"]), True, "this machine's model server"),
    (dict(free=19.9), True, "19.9 GB free")])
def test_what_stops_a_cell_from_starting(change, known, why):
    assert host().look([]) == ([], [])
    change = dict(change)
    if "machine" in change:
        change["machine"] = FakeMachine(**change["machine"])
    found, unread = host(**change).look(["qwen2.5:7b"])
    assert why in (found if known else unread)[0]
    assert not (unread if known else found)


def test_a_slurm_job_has_no_battery_and_no_lid():
    """What the laptop lacks is no reason there; a full disk and another
    client are."""
    bare = FakeMachine(power="battery", lid=True)
    node = host(machine=bare, local=False, shared=["gemma2:9b"])
    assert node.look([]) == ([], [])
    assert host(machine=FakeMachine(power=None, lid=None),
                local=False).look([]) == ([], [])
    assert host(local=False, free=1.0).look([])[0]
    assert host(FakeServer(["gemma2:9b"]), local=False).look([])[0]


def test_the_app_not_running_is_no_client():
    laptop = host()

    def refused():
        raise grid_host.urllib.error.URLError(ConnectionRefusedError(61))

    laptop.shared.loaded = refused
    assert laptop.look([]) == ([], [])
    laptop.shared.loaded = lambda: (_ for _ in ()).throw(TimeoutError())
    assert laptop.look([])[1]


def test_the_batch_size_is_asked_for_at_the_load(monkeypatch):
    """Ollama picks 512 or 1,024 from the free memory, and gave all of
    512, 1,024 and 512 in three loads in a row."""
    sent = []
    server = grid_host.Ollama("http://x")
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


def test_a_model_partly_on_the_cpu_is_refused():
    """An A4000 somebody else fills: Ollama would split the model, and
    answer, slowly."""
    server = FakeServer()
    server.half = ["qwen2.5:7b (1 of 2 bytes)"]
    with pytest.raises(RuntimeError, match="not wholly on the GPU: qwen"):
        host(server).prepare([CHAT])


def test_what_is_partly_on_the_gpu(monkeypatch):
    server = grid_host.Ollama("http://x")
    monkeypatch.setattr(server, "_call", lambda *a, **k: {"models": [
        {"name": "a", "size": 10, "size_vram": 10},
        {"name": "b", "size": 10, "size_vram": 4}, {"name": "c",
                                                    "size": 10}]})
    assert server.partly() == ["b (4 of 10 bytes)", "c (0 of 10 bytes)"]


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


# -- one job ------------------------------------------------------------------

KIND = {"platform": "linux-x86_64", "gpu": "NVIDIA RTX A4000"}
SERVER = {"version": "0.40.16",
          "digests": {"qwen2.5:7b": "a", EMBED: "b"}}
RUNNERS = {m: {"batch": "512", "context": "1", "load_mode": None}
           for m in (CHAT, EMBED)}
KEY = "-".join(["not", "a", "key"] * 2)


def cell(name="a", paid=False, locus="kernel", block="v1", model=CHAT,
         backend="inhouse"):
    return {"name": name, "stage": "v1", "block": block, "paid": paid,
            "users": 2, "method": "kernel_shared", "locus": locus,
            "model": "qwen", "backend": backend,
            "local_models": [m for m in (model, EMBED) if m],
            "rate_usd": 0.1, "seconds": 1.0,
            "mode": ["--provider", "in-house"],
            "harness": ["--no-judge", "--trials", "2"],
            "sha256": f"sha-{name}"}


class FakeServices:
    """``grid_services`` with the starting left out: the kernel writes
    its log, the harness its log and results."""

    ServiceError = grid_services.ServiceError
    secret_values = staticmethod(grid_services.secret_values)
    find_keys = staticmethod(grid_services.find_keys)

    def __init__(self, status=0, log="", harness_log="", results=True,
                 during=None, kernel_error=None):
        self.status, self.log, self.results = status, log, results
        self.harness_log, self.during = harness_log, during
        self.kernel_error = kernel_error
        self.ran, self.started, self.envs = [], [], []
        self.stopped, self.kind, self.key_reads = 0, KIND, []

    def Processes(self, note):
        return self

    def hardware(self):
        return {"kind": self.kind, "host": "node1", "gpus": []}

    def read_keys(self, path):
        self.key_reads.append(path)
        return {"AZURE_API_KEY": KEY, "AZURE_API_BASE": "https://x"}

    def start_ollama(self, processes, folder, work, binary, models):
        self.started.append("ollama")
        return "http://127.0.0.1:1"

    def start_neo4j(self, processes, folder, work, how):
        self.started.append("neo4j")
        return {"NEO4J_URI": "bolt://127.0.0.1:2", "NEO4J_PASSWORD": "pw"}

    def kernel_config(self, work, mode, models, ollama):
        return work / "config.yaml"

    def local_env(self, work, **extra):
        return dict(extra)

    def answers(self, url):
        return True

    def start_kernel(self, processes, folder, work, config, env):
        if self.kernel_error:
            raise self.ServiceError(self.kernel_error)
        self.started.append("kernel")
        self.envs.append(env)
        (folder / "kernel.log").write_text(self.log)
        (work / "store.db").write_text("rows")
        return "http://127.0.0.1:3"

    def start(self, command, cwd, log, env):
        args = [str(c) for c in command]
        self.ran.append(args)
        self.envs.append(env)
        log.write_text(self.harness_log)
        out = Path(args[args.index("--output") + 1])
        if self.results:
            (out / "results_kernel_shared.json").write_text("{}")
        if self.during:
            self.during()
        looks = iter([None] * 3)
        return SimpleNamespace(
            returncode=self.status,
            poll=lambda: next(looks, 0) if self.during else 0)

    def stop(self, process):
        self.stopped += 1

    def stop_all(self):
        self.stopped += 1


REAL_JOB = grid_job.Job


@pytest.fixture(autouse=True)
def own_process():
    """A job closes its files to others, and at its end ignores signals,
    for its whole process: here that is pytest's."""
    old = os.umask(0o022)
    kept = {s: signal.getsignal(s) for s in (signal.SIGTERM,
                                             signal.SIGINT)}
    yield
    os.umask(old)
    for number, handler in kept.items():
        signal.signal(number, handler)


@pytest.fixture
def job(tmp_path, monkeypatch):
    """``make(cell, **options)``: a Job over a new folder; the checks of a
    results file pass unless ``why`` is set."""
    monkeypatch.setattr(grid_job, "WATCH_SECONDS", 0.0)
    real = grid_job.same_code
    make_code = {"cells": [], "driver": []}
    monkeypatch.setattr(
        grid_job, "same_code", lambda commits, where=None: make_code[
            "driver" if where else "cells"])
    numbers = iter(range(100))

    def make(one=None, why=(), services=None, machine=None, server=None,
             local=True, given_host=None, **options):
        folder = tmp_path / f"job{next(numbers)}"
        folder.mkdir()
        (folder / "job.json").write_text(json.dumps({
            "role": "grid", "dry": False, "where": "local" if local else "slurm",
            "cell": one or cell(), "run_id": "p-1--a",
            "commits": {"harness": "c", "kernel": "c"},
            "driver": {"harness": "d", "kernel": "d"},
            "site": {"ollama": {"binary": "ollama", "models": "m"},
                     "neo4j": {}, "env_file": "/k/grid.env",
                     "scratch": None},
            "cap_usd": None, "local_models": [CHAT, EMBED],
            "models": ["qwen2.5:7b:ollama"], "lost": [],
            "expected": {"kind": KIND, "server": SERVER,
                         "runners": RUNNERS}, **options}))
        made = REAL_JOB(folder, services or FakeServices(),
                        given_host or host(server, machine, local=local))
        made.check_results = lambda: list(why)
        return made

    make.code, make.real_same_code = make_code, real
    return make


def verdict(made):
    names = [n for n in ("cell.json", "cell_failed.json", "refused.json",
                         "probe.json") if (made.folder / n).exists()]
    assert len(names) <= 1
    return (names[0], json.loads((made.folder / names[0]).read_text())) \
        if names else (None, None)


def failed(made):
    assert made.run() == grid_job.FAILED
    name, record = verdict(made)
    assert name == "cell_failed.json"
    return "; ".join(record["why"]), record["stop"]


def test_a_finished_cell_says_what_it_ran_on(job):
    made = job()
    assert made.run() == grid_job.DONE
    name, record = verdict(made)
    assert name == "cell.json" and record["why"] == []
    assert record["hardware"] == {"kind": KIND, "host": "node1", "gpus": []}
    assert record["server"]["is"] == SERVER
    assert record["runners"] == RUNNERS
    assert record["driver"] == {"harness": "d", "kernel": "d"}
    assert record["commits"] == {"harness": "c", "kernel": "c"}
    assert record["machine"]["power"] == ["ac", "ac"]
    results = (made.folder / "results_kernel_shared.json").read_bytes()
    assert record["results"] == grid_job.hashlib.sha256(results).hexdigest()
    assert made.services.stopped and made.services.started == [
        "ollama", "kernel"]


def test_the_harness_meets_its_own_kernel_and_stores(job):
    made = job()
    made.run()
    env = made.services.envs[-1]
    assert env["CEREBRUM_KERNEL_URL"] == "http://127.0.0.1:3"
    for name in ("CEREBRUM_NATIVE_MEMORY_DIR",
                 "CEREBRUM_REPLICATED_MEMORY_DIR"):
        assert env[name].startswith(str(made.folder))
    (args,) = made.services.ran
    assert args[args.index("--backend-ledger") + 1] == str(
        made.folder / "spend.jsonl")
    assert args[args.index("--ledger-scope") + 1] == "all"


@pytest.mark.parametrize("log, locus, block, why", [
    ("add_memory: agent=x", "native", "v2", "memory operations"),
    ("Stored conversation memory", "kernel", "v2", "chat turns stored")])
def test_a_failed_log_check_leaves_no_complete_cell(job, log, locus, block,
                                                    why):
    """Known issue 66: its results are there and they pass."""
    found, stop = failed(job(cell(locus=locus, block=block),
                             services=FakeServices(log=log)))
    assert why in found and not stop


def test_a_chat_turn_is_v1s_to_store(job):
    assert job(services=FakeServices(log="Stored conversation memory")
               ).run() == grid_job.DONE


def test_results_that_are_not_the_cells_fail_it(job):
    found, stop = failed(job(why=["2 trials, not users 0 to 1"]))
    assert "not users 0 to 1" in found and not stop


@pytest.mark.parametrize("status, why, ceiling", [
    (grid_job.HARNESS_CEILING, "stopped at the ceiling", True),
    (grid_job.HARNESS_FAILED_TRIAL, "user 1 failed: boom", False),
    (3, "ended with status 3", False)])
def test_how_the_harness_ended(job, status, why, ceiling):
    made = job(services=FakeServices(
        status, harness_log="STOPPED AT A FAILED TRIAL: user 1 failed: "
                            "boom"))
    found, _ = failed(made)
    assert why in found and verdict(made)[1]["ceiling"] is ceiling


def test_a_spoiled_machine_ends_the_cell_and_the_run(job):
    """The charger pulled out during a cell."""
    laptop = FakeMachine()
    services = FakeServices(
        during=lambda: setattr(laptop, "power", "battery"))
    found, stop = failed(job(services=services, machine=laptop))
    assert "on battery" in found and stop and services.stopped >= 2


def test_another_client_ends_the_cell_and_the_run(job):
    server = FakeServer()
    found, stop = failed(job(server=server, services=FakeServices(
        during=lambda: server.names.append("gemma2:9b"))))
    assert "gemma2:9b" in found and stop


REFUSED = "litellm.APIError: AzureException APIError - Forbidden"


@pytest.mark.parametrize("locus, logs", [
    ("kernel", dict(log=REFUSED)),
    # Agents that keep their own memory extract in the harness's process.
    ("native", dict(harness_log=REFUSED))])
def test_a_refused_model_call_stops_the_run(job, locus, logs):
    found, stop = failed(job(cell(locus=locus),
                             services=FakeServices(**logs)))
    assert "refused or dropped" in found and stop


def test_the_local_servers_own_error_stops_nothing(job):
    """A Llama call once ended with Ollama's "token repeat limit
    reached": the writer asks again, and a trial it fails is a failed
    trial. It is counted."""
    made = job(services=FakeServices(
        log="litellm.APIConnectionError: OllamaException - token repeat "
            "limit reached"))
    assert made.run() == grid_job.DONE
    assert verdict(made)[1]["local_errors"] == 1


def test_the_recorded_traceback_of_one_stops_nothing():
    """2026-11-01: its source line "raise APIConnectionError(" names no
    server."""
    text = (DATA / "ollama_error_traceback.log").read_text()
    assert "raise APIConnectionError(" in text
    found = grid_job.log_problems(text, cell("a"))
    assert found["run"] == [] and found["local_errors"] >= 3
    azure = text.replace("OllamaException", "AzureException").replace(
        "ollama", "azure").replace("Ollama", "Azure")
    assert grid_job.log_problems(azure, cell("a"))["run"]


def test_one_slow_answer_ends_no_cell(job):
    """The job looks thousands of times."""
    server = FakeServer()
    quiet = FakeServices(during=lambda: setattr(server, "deaf",
                                                grid_job.UNREAD - 1))
    real = quiet.start

    def started(*args):
        process, looks = real(*args), iter([None] * 20)
        process.poll = lambda: next(looks, 0)
        return process

    quiet.start = started
    assert job(server=server, services=quiet).run() == grid_job.DONE
    # One that stays silent does end it.
    server.names.clear()
    quiet.during = lambda: setattr(server, "deaf", 10 ** 6)
    found, stop = failed(job(server=server, services=quiet))
    assert "does not answer" in found and stop


def test_a_server_that_changed_under_a_cell_ends_the_run(job):
    server = FakeServer()
    found, stop = failed(job(server=server, services=FakeServices(
        during=lambda: setattr(server, "_version", "0.40.21"))))
    assert "0.40.21" in found and stop


def test_a_server_gone_at_the_end_fails_the_cell_with_its_reason(job):
    server = FakeServer()

    def gone():
        raise ConnectionRefusedError("refused")

    found, stop = failed(job(server=server, services=FakeServices(
        during=lambda: setattr(server, "version", gone))))
    assert "does not answer" in found and stop


def test_a_sleep_anywhere_in_a_cell_fails_it(job):
    """Between two trials too, which no trial's record shows."""
    laptop = FakeMachine()
    laptop.Watch = lambda: SimpleNamespace(
        stop=lambda: {"slept_seconds": 100.0})
    assert "slept 100.0 s" in failed(job(machine=laptop))[0]


def test_code_that_changed_under_a_cell_fails_it(job):
    made = job(services=FakeServices(
        during=lambda: job.code["cells"].append("kernel")))
    assert "the code changed" in failed(made)[0]


@pytest.mark.parametrize("what, change, why", [
    ("batch", {"batch": "1024"}, "the grid's with"),
    ("context", {"context": "4096"}, "the grid's with"),
    # How the weights are read is Ollama's choice, and recorded.
    ("load mode", {"load_mode": "none"}, None)])
def test_a_load_unlike_the_grids_ends_the_run(job, what, change, why):
    expected = {"kind": KIND, "server": SERVER, "runners": {
        **RUNNERS, CHAT: {**RUNNERS[CHAT], **change}}}
    made = job(expected=expected)
    if why is None:
        assert made.run() == grid_job.DONE
    else:
        found, stop = failed(made)
        assert why in found and stop and made.services.ran == []


def test_a_kernel_that_does_not_start_ends_the_run(job):
    found, stop = failed(job(services=FakeServices(
        kernel_error="the kernel died: see kernel.log")))
    assert "the kernel died" in found and stop


def test_a_cell_without_a_results_file_fails(job):
    made = job(services=FakeServices(3, results=False))
    del made.check_results
    found, stop = failed(made)
    assert "status 3" in found and "no results file" in found and not stop


def test_a_paid_cell_ended_by_the_machine_books_its_user(job):
    laptop = FakeMachine()
    made = job(cell(paid=True), cap_usd=0.4, machine=laptop,
               services=FakeServices(during=lambda: setattr(
                   laptop, "power", "battery")))
    failed(made)
    (row,) = (made.folder / "spend.jsonl").read_text().splitlines()
    assert json.loads(row)["usd"] == 0.1


def test_a_cells_log_begins_where_the_loading_ended(tmp_path):
    """The models' own loading is no chat of the cell."""
    log = tmp_path / "ollama.log"
    server = grid_host.Ollama("http://x", log, tmp_path)
    assert server.mark() == 0
    log.write_text((DATA / "ollama_restore.log").read_text())
    before = server.since(0)
    assert before["prompts"] == 1
    mark = server.mark()
    assert mark == log.stat().st_size
    with open(log, "a") as handle:
        handle.write('[GIN] 2026/12/12 - 21:00:00 | 200 | 1ms | 127.0.0.1 '
                     '| GET      "/api/ps"\n')
    later = server.since(mark)
    assert later["prompts"] == 0 and later["requests"] == {"/api/ps": 1}
    log.write_text("")
    assert server.since(mark)["rotated"]


# -- what refuses, with nothing run -------------------------------------------

def refused(made):
    assert made.run() == grid_job.REFUSED
    name, record = verdict(made)
    assert name == "refused.json" and made.services.ran == []
    assert "kernel" not in made.services.started
    assert made.services.stopped and not made.work.exists()
    return "; ".join(record["why"])


def test_a_flat_battery_refuses(job):
    assert "on battery" in refused(job(
        machine=FakeMachine(power="battery")))


def test_another_gpu_version_or_digest_refuses(job):
    other = FakeServices()
    other.kind = {**KIND, "gpu": "NVIDIA GeForce RTX 2080 Ti"}
    found = refused(job(services=other))
    assert "2080" in found and "A4000" in found
    assert "0.40.21" in refused(job(server=FakeServer(version="0.40.21")))
    server = FakeServer()
    server.digests = lambda: {CHAT: "z", EMBED: "b"}
    assert "the grid's" in refused(job(server=server))
    server.digests = lambda: {EMBED: "b"}
    assert "lacks ['qwen2.5:7b']" in refused(job(server=server))


def test_the_probe_may_have_read_more_models_than_the_cell_uses(job):
    """The documented first steps on iLab: a probe of every free cell's
    models, then one Qwen cell."""
    wide = {"version": "0.40.16",
            "digests": {**SERVER["digests"], "llama3.1:8b": "c"}}
    made = job(expected={"kind": KIND, "server": wide, "runners": {
        **RUNNERS, "llama3.1:8b": RUNNERS[CHAT]}})
    assert made.run() == grid_job.DONE
    narrow = {"version": "0.40.16", "digests": {EMBED: "b"}}
    assert "the grid's" in refused(job(expected={
        "kind": KIND, "server": narrow, "runners": RUNNERS}))


def test_changed_code_refuses(job):
    job.code["cells"].append("kernel")
    assert "code the cells run on" in refused(job())
    job.code["cells"].clear()
    # A job that waited in a queue while its driver was mended.
    job.code["driver"].append("kernel")
    assert "driver changed" in refused(job())


@pytest.mark.parametrize("harness", [
    ["--trials", "2"], ["--no-judge", "--judge", "gpt-5.4"]])
def test_a_command_that_could_judge_is_refused(job, harness):
    assert "never judges" in refused(job({**cell(), "harness": harness}))


def test_a_cells_database_is_graphitis_alone(job):
    made = job(cell(backend="graphiti"))
    assert made.run() == grid_job.DONE
    assert made.services.started == ["ollama", "neo4j", "kernel"]
    assert made.services.envs[0]["NEO4J_PASSWORD"] == "pw"


# -- the key ------------------------------------------------------------------

def test_a_free_cell_never_reads_the_key(job):
    made = job()
    made.run()
    assert made.services.key_reads == []
    assert not any("AZURE_API_KEY" in env for env in made.services.envs)


def test_a_paid_cell_needs_a_ceiling_and_then_reads_the_key(job):
    assert "no yes was given" in refused(job(cell(paid=True)))
    made = job(cell(paid=True), cap_usd=0.4)
    assert made.run() == grid_job.DONE
    assert made.services.key_reads == [Path("/k/grid.env")]
    assert all(e["AZURE_API_KEY"] == KEY for e in made.services.envs)
    (args,) = made.services.ran
    assert args[args.index("--backend-ceiling") + 1] == "0.4"
    assert not any(KEY in a for a in args)


@pytest.mark.parametrize("where", ["log", "harness_log", "store"])
def test_a_key_in_what_the_job_wrote_fails_the_cell(job, where):
    services = FakeServices(**({where: f"oops {KEY} oops"}
                               if where != "store" else {}))
    made = job(cell(paid=True), cap_usd=0.4, services=services)
    if where == "store":
        services.during = lambda: (made.work / "x.db").write_bytes(
            b"\0" * 10 + KEY.encode())
    found, stop = failed(made)
    assert "the key is in" in found and stop and KEY not in found


def end(made, monkeypatch):
    """The program around a job, as its folder sees it."""
    monkeypatch.setattr(grid_job, "Job", lambda folder: made)
    return grid_job.main([str(made.folder)])


def test_an_interrupted_cell_is_searched_for_the_key_too(job, monkeypatch):
    """A time limit is when a traceback with the key is likely."""
    def cut():
        (made.work / "x.db").write_text(KEY)
        raise grid_job.Interrupted("SIGTERM")

    services = FakeServices(harness_log=f"oops {KEY}", during=cut)
    made = job(cell(paid=True), cap_usd=0.4, services=services)
    end(made, monkeypatch)
    name, record = verdict(made)
    assert name == "cell_failed.json" and record["stop"]
    why = "; ".join(record["why"])
    assert "cell.log" in why and "x.db" in why and KEY not in why
    # What is packed is copied: stores with the key are not.
    assert not (made.folder / "stores.tar.gz").exists()
    assert not made.work.exists()


def test_a_kernel_that_died_is_searched_for_the_key_too(job, monkeypatch):
    services = FakeServices()

    def start_kernel(processes, folder, work, config, env):
        (folder / "kernel.log").write_text(f"Traceback {KEY}")
        raise services.ServiceError("the kernel died")

    services.start_kernel = start_kernel
    made = job(cell(paid=True), cap_usd=0.4, services=services)
    assert end(made, monkeypatch) == grid_job.FAILED
    why = "; ".join(verdict(made)[1]["why"])
    assert "the kernel died" in why and "the key is in" in why


def test_the_user_in_flight_is_booked(job, monkeypatch):
    """Their calls were made, and the harness writes a user's line when
    the user is done. A line cut short is booked as well."""
    def cut():
        (made.folder / "spend.jsonl").write_text(
            '{"run_id": "p-1--a", "usd": 0.05, "priced": true}\n{"run_')
        raise grid_job.Interrupted("SIGTERM")

    made = job(cell(paid=True), cap_usd=0.4,
               services=FakeServices(during=cut))
    assert end(made, monkeypatch) == grid_job.INTERRUPTED
    rows = [json.loads(line) for line in
            (made.folder / "spend.jsonl").read_text().splitlines()]
    assert [row["usd"] for row in rows] == [0.05, 0.1]
    assert rows[1]["priced"] is False and rows[1]["run_id"] == "p-1--a"
    # A full disk while it is written loses none of the lines before.
    made = job(cell(paid=True), cap_usd=0.4)
    path = made.folder / "spend.jsonl"
    path.write_text('{"run_id": "p-1--a", "usd": 20.0}\n')
    made.in_flight, write = True, Path.write_text

    def full(self, text, *args, **options):
        write(self, "")
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as m:
        m.setattr(Path, "write_text", full)
        with pytest.raises(OSError):
            made.book()
    assert "20.0" in path.read_text()
    # One that ended by itself wrote its own.
    made = job(cell(paid=True), cap_usd=0.4)
    assert end(made, monkeypatch) == grid_job.DONE
    assert not (made.folder / "spend.jsonl").exists()


def test_what_a_job_writes_is_its_owners_alone(job):
    made = job()
    made.run()
    assert stat.S_IMODE(made.folder.stat().st_mode) == 0o700
    for name in ("cell.json", "kernel.log", "started.json"):
        assert not stat.S_IMODE((made.folder / name).stat().st_mode) & 0o077


# -- the stores ---------------------------------------------------------------

def test_the_stores_come_back_packed(job, tmp_path):
    scratch = tmp_path / "scratch"
    for place in (None, str(scratch)):
        made = job(site={"ollama": {"binary": "o", "models": "m"},
                         "neo4j": {}, "env_file": "k", "scratch": place})
        made.run()
        # Ollama's throwaway key pair is no record.
        (made.work / "ollama_home").mkdir()
        (made.work / "ollama_home" / "id_ed25519").write_text("k")
        if place:
            assert made.work.parent == scratch
        made.close_work()
        assert not made.work.exists()
        listed = subprocess.run(
            ["tar", "tzf", str(made.folder / "stores.tar.gz")],
            capture_output=True, text=True).stdout
        assert "stores/store.db" in listed and "id_ed25519" not in listed
    assert list(scratch.iterdir()) == []


@pytest.mark.parametrize("scratch, why", [
    ("$NO_SUCH_VARIABLE/x", "NO_SUCH_VARIABLE"), ("here", "not a full")])
def test_a_scratch_that_is_no_place_refuses(job, monkeypatch, tmp_path,
                                            scratch, why):
    """Taken literally it was a directory beside the code, on the network
    drive."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))

    def made(where):
        return job(site={"ollama": {"binary": "o", "models": "m"},
                         "neo4j": {}, "env_file": "k", "scratch": where})

    assert why in refused(made(scratch))
    fine = made("~/scratch")
    assert fine.run() == grid_job.DONE
    assert fine.work.parent == tmp_path / "home" / "scratch"


def test_a_signal_while_the_stores_are_packed_loses_nothing(
        job, monkeypatch, tmp_path):
    """Slurm signals again at the limit."""
    made = job(site={"ollama": {"binary": "o", "models": "m"},
                     "neo4j": {}, "env_file": "k",
                     "scratch": str(tmp_path / "scratch")})
    real = made.close_work

    def packed():
        os.kill(os.getpid(), signal.SIGTERM)
        real()

    made.close_work = packed
    assert end(made, monkeypatch) == grid_job.DONE
    assert (made.folder / "stores.tar.gz").exists()
    assert list((tmp_path / "scratch").iterdir()) == []


def test_a_folder_runs_once(job, monkeypatch):
    """``sbatch job.sh`` typed twice: the second packed and deleted the
    first one's stores, or paid for the cell again."""
    made = job()
    assert end(made, monkeypatch) == grid_job.DONE
    before = {p.name: p.read_bytes() for p in made.folder.iterdir()}
    again = REAL_JOB.__new__(REAL_JOB)
    again.__dict__.update(made.__dict__, services=FakeServices())
    assert end(again, monkeypatch) == grid_job.REFUSED
    assert again.services.started == []
    assert {p.name: p.read_bytes()
            for p in made.folder.iterdir()} == before


# -- the probe ----------------------------------------------------------------

def test_the_probe_reads_what_every_cell_must_meet(job):
    made = job({**cell("probe"), "backend": "graphiti"}, role="probe",
               expected={})
    assert made.run() == grid_job.DONE
    name, record = verdict(made)
    assert name == "probe.json" and made.services.ran == []
    assert record["hardware"]["kind"] == KIND
    assert record["server"] == SERVER and record["runners"] == RUNNERS
    assert record["kernel"] is True
    assert made.services.started == ["ollama", "neo4j", "kernel"]
    assert json.loads((made.folder / "work.json").read_text())[
        "stores"] == str(made.work)
    bad = job({**cell("probe")}, role="probe", expected={},
              services=FakeServices(kernel_error="the kernel died"))
    assert failed(bad)[1]


def test_every_cells_kernel_starts_from_the_committed_example(tmp_path):
    """Its mode applied, its stores and server its own, and no key."""
    import yaml

    sys.path.insert(0, str(ROOT / "scripts"))
    import run_grid

    modes = {tuple(c["mode"]) for c in run_grid.load_plan()}
    assert len(modes) > 15
    for number, mode in enumerate(sorted(modes)):
        work = tmp_path / str(number)
        work.mkdir()
        path = grid_services.kernel_config(
            work, list(mode), ["gpt-4o:azure", "qwen2.5:7b:ollama"],
            "http://127.0.0.1:7")
        made = yaml.safe_load(path.read_text())
        assert made["llms"]["models"] == [
            {"name": "gpt-4o", "backend": "azure"},
            {"name": CHAT, "backend": "ollama",
             "hostname": "http://127.0.0.1:7"}]
        memory = made["memory"]
        assert memory["embedding"]["ollama_base_url"] == "http://127.0.0.1:7"
        assert memory["tombstones_path"].startswith(str(work))
        assert memory["provider"] == mode[mode.index("--provider") + 1]
        assert memory["max_memory_tokens"] == int(
            mode[mode.index("--budget") + 1])
        keys = made["api_keys"]
        assert not any(v for k, v in keys.items() if k != "huggingface")
        assert not any(keys["huggingface"].values())
        assert "11434" not in json.dumps(made["llms"]) \
            and "localhost:11434" not in json.dumps(memory["embedding"])


def test_a_recorded_commit_git_cannot_find_is_said_so(job, monkeypatch):
    """Subtask 23c: a clone without the recorded commit (the history
    rewrite of 2026-12-16) refuses with git's reason, before and after
    the cell, never as code that changed."""
    def missing(commits, where=None):
        raise grid_job.GitFailed("kernel: e24a9de is not in this clone "
                                 "(docs/COMMIT_MAP.md)")

    monkeypatch.setattr(grid_job, "same_code", missing)
    why = refused(job())
    assert "COMMIT_MAP" in why and "code the cells run on" not in why


def test_a_commit_lost_while_a_cell_ran_fails_it_saying_so(job,
                                                          monkeypatch):
    """The check after the cell: git failing there fails the cell with
    git's reason, not "the code changed" (Subtask 23c)."""
    def lost(commits, where=None):
        raise grid_job.GitFailed("kernel: e24a9de is not in this clone "
                                 "(docs/COMMIT_MAP.md)")

    made = job(services=FakeServices(during=lambda: monkeypatch.setattr(
        grid_job, "same_code", lost)))
    why = failed(made)[0]
    assert "could not be compared" in why and "COMMIT_MAP" in why
    assert "the code changed" not in why

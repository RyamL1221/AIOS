"""What a grid job starts for itself, and how the key reaches it
(scripts/grid_services.py; NeurIPS Subtask 23a, docs/FULL_GRID.md, "On
iLab"). The processes and files are real; the model server is a script
that records what it was given."""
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
import grid_services as services  # noqa: E402

KEY = "-".join(["not", "a", "key"] * 2)


# -- the key ------------------------------------------------------------------

@pytest.fixture
def key_file(tmp_path):
    path = tmp_path / "grid.env"
    path.write_text("".join(f'{name}="{value}"\n' for name, value in (
        ("AZURE_API_KEY", KEY), ("AZURE_API_BASE", "https://x.y"),
        ("NEO4J_PASSWORD", "the-shared-container's"))))
    path.chmod(0o600)
    return path


def test_the_key_is_read_from_a_file_of_ones_own(key_file):
    found = services.read_keys(key_file)
    # The job's database is its own, not the file's.
    assert found == {"AZURE_API_KEY": KEY, "AZURE_API_BASE": "https://x.y"}
    assert services.secret_values(found) == [KEY]


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o620, 0o644])
def test_a_key_file_others_can_read_is_refused(key_file, mode):
    key_file.chmod(mode)
    with pytest.raises(services.ServiceError, match="chmod 600") as e:
        services.read_keys(key_file)
    assert KEY not in str(e.value)


def test_a_key_file_of_anothers_or_without_a_key_is_refused(
        key_file, monkeypatch):
    with pytest.raises(services.ServiceError, match="no key file"):
        services.read_keys(key_file.with_name("gone"))
    monkeypatch.setattr(services.os, "getuid", lambda: 10 ** 6)
    with pytest.raises(services.ServiceError, match="another user"):
        services.read_keys(key_file)
    monkeypatch.undo()
    key_file.write_text("COLOUR=blue\n")
    with pytest.raises(services.ServiceError, match="holds no key"):
        services.read_keys(key_file)


def test_no_child_inherits_a_credential(monkeypatch):
    for name in ("AZURE_API_KEY", "ANTHROPIC_AUTH_TOKEN", "NEO4J_URI",
                 "MY_SECRET", "HF_TOKEN"):
        monkeypatch.setenv(name, "x" * 10)
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "1")
    env = services.clean_env(AZURE_API_BASE="given")
    assert not {"AZURE_API_KEY", "ANTHROPIC_AUTH_TOKEN", "NEO4J_URI",
                "MY_SECRET", "HF_TOKEN"} & set(env)
    assert env["AZURE_API_BASE"] == "given"
    assert env["CUDA_VISIBLE_DEVICES"] == "1"
    # Nor does the kernel find the checkout's .env by itself.
    assert env["PYTHON_DOTENV_DISABLED"] == "1"


def test_a_proxy_is_not_asked_for_the_jobs_own_services(monkeypatch):
    monkeypatch.setenv("http_proxy", "http://proxy:1")
    monkeypatch.setenv("no_proxy", "example.edu")
    env = services.clean_env()
    for name in ("no_proxy", "NO_PROXY"):
        assert env[name].split(",")[-2:] == ["127.0.0.1", "localhost"]
    assert "example.edu" in env["no_proxy"]
    assert env["http_proxy"] == "http://proxy:1"


def test_a_proxy_is_not_asked_by_the_job_itself(tmp_path):
    """The job looks at its own services too: with a proxy in the login
    environment, no Ollama ever "started"."""
    code = ("import http.server, sys, threading\n"
            f"sys.path.insert(0, {str(ROOT / 'scripts')!r})\n"
            "import grid_services, {name}\n"
            "s = http.server.ThreadingHTTPServer(('127.0.0.1', 0),"
            " http.server.SimpleHTTPRequestHandler)\n"
            "threading.Thread(target=s.serve_forever, daemon=True).start()\n"
            "try: {name}.main(['--help'])\n"
            "except SystemExit: pass\n"
            "print(grid_services.answers("
            "'http://127.0.0.1:%d/' % s.server_port))\n")
    for name in ("grid_job", "run_grid_judge", "run_grid"):
        done = subprocess.run(
            [sys.executable, "-c", code.replace("{name}", name)],
            capture_output=True, text=True, cwd=tmp_path,
            env={**{k: v for k, v in os.environ.items()
                    if k.lower() != "no_proxy"},
                 "http_proxy": "http://127.0.0.1:9"})
        assert done.stdout.splitlines()[-1] == "True", (name, done.stderr)


def test_the_switch_that_keeps_a_env_file_unread(tmp_path):
    """It is python-dotenv's own: without it ``load_dotenv`` reads."""
    (tmp_path / ".env").write_text("PLANTED=yes\n")
    (tmp_path / "a.py").write_text(
        "import os, dotenv; dotenv.load_dotenv()\n"
        "print(os.environ.get('PLANTED'))\n")
    for env, seen in ((services.clean_env(), "None"),
                      (dict(os.environ, PYTHON_DOTENV_DISABLED=""), "yes")):
        done = subprocess.run([sys.executable, str(tmp_path / "a.py")],
                              capture_output=True, text=True, env=env)
        assert done.stdout.strip() == seen


def test_a_key_is_found_wherever_it_lies(tmp_path, monkeypatch):
    (tmp_path / "sub").mkdir()
    (tmp_path / "clean.log").write_text("nothing here")
    (tmp_path / "sub" / "store.db").write_bytes(
        b"\0" * 100 + KEY.encode() + b"\0")
    # Across the edge of two blocks of the read.
    edge = (1 << 22) - 5
    (tmp_path / "edge.log").write_bytes(b"x" * edge + KEY.encode())
    assert services.find_keys(tmp_path, [KEY]) == [
        "edge.log", "sub/store.db"]
    assert services.find_keys(tmp_path, []) == []
    # One that is gone by then holds nothing.
    real = Path.rglob
    monkeypatch.setattr(Path, "rglob", lambda self, p: [
        *real(self, p), tmp_path / "gone"])
    monkeypatch.setattr(Path, "is_file", lambda self: True
                        if self.name == "gone" else self.exists()
                        and not self.is_dir())
    assert services.find_keys(tmp_path, [KEY]) == [
        "edge.log", "sub/store.db"]
    monkeypatch.undo()
    # One that cannot be read is named: it was not searched.
    locked = tmp_path / "locked"
    locked.write_text("?")
    locked.chmod(0)
    try:
        assert "locked (cannot be read)" in services.find_keys(
            tmp_path, [KEY])
    finally:
        locked.chmod(0o600)


# -- processes ----------------------------------------------------------------

def test_stopping_the_harness_stops_what_it_started(tmp_path):
    """Known issue 66: a stopped driver left its harness writing."""
    processes = services.Processes(tmp_path / "pids.json")
    child = tmp_path / "child"
    process = processes.start(
        ["bash", "-c", f"sleep 600 & echo $! > {child}; wait"], tmp_path,
        tmp_path / "log", dict(os.environ))
    assert json.loads((tmp_path / "pids.json").read_text()) == [process.pid]
    deadline = time.monotonic() + 10
    while not (child.exists() and child.read_text().strip()) \
            and time.monotonic() < deadline:
        time.sleep(0.05)
    pid = int(child.read_text())
    processes.stop_all()
    assert process.returncode is not None and processes.running == []
    assert json.loads((tmp_path / "pids.json").read_text()) == []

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


def test_a_service_that_dies_is_not_waited_for(tmp_path):
    processes = services.Processes()
    process = processes.start(["false"], tmp_path, tmp_path / "x.log",
                              dict(os.environ))
    with pytest.raises(services.ServiceError, match="x died: see x.log"):
        services.wait_for(lambda: False, process, "x", tmp_path / "x.log",
                          30)
    waiting = processes.start(["sleep", "60"], tmp_path, tmp_path / "y.log",
                              dict(os.environ))
    with pytest.raises(services.ServiceError, match="y did not start"):
        services.wait_for(lambda: False, waiting, "y", tmp_path / "y.log",
                          0.1)
    processes.stop(waiting)
    # Something else answers on its port.
    process.wait()
    with pytest.raises(services.ServiceError, match="x died"):
        services.wait_for(lambda: True, process, "x", tmp_path / "x.log",
                          30)


# -- the model server ---------------------------------------------------------

SERVER = f"""#!{sys.executable}
import http.server, json, os, sys
json.dump({{"args": sys.argv[1:], "env": dict(os.environ)}},
          open(os.environ["HOME"] + "/seen.json", "w"))
host, port = os.environ["OLLAMA_HOST"].split(":")
print(f"Listening on {{host}}:{{port}}", flush=True)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers()
        self.wfile.write(b"{{}}")
http.server.HTTPServer((host, int(port)), H).serve_forever()
"""


def test_two_jobs_have_a_model_server_each(tmp_path, monkeypatch):
    """Without root: a file, a port, a home and a log of the job's own;
    the models are shared, and never pruned."""
    binary, models = tmp_path / "bin" / "ollama", tmp_path / "models"
    binary.parent.mkdir()
    binary.write_text(SERVER)
    binary.chmod(0o755)
    processes = services.Processes()
    # A setting of the shell that launched it, unlike the probe's.
    monkeypatch.setenv("OLLAMA_KV_CACHE_TYPE", "q4_0")
    try:
        with pytest.raises(services.ServiceError, match="no Ollama models"):
            services.start_ollama(processes, tmp_path, tmp_path,
                                  str(binary), models)
        (models / "manifests").mkdir(parents=True)
        with pytest.raises(services.ServiceError, match="no Ollama at"):
            services.start_ollama(processes, tmp_path, tmp_path,
                                  str(tmp_path / "gone"), models)
        urls = []
        for name in ("one", "two"):
            folder = tmp_path / name
            folder.mkdir()
            urls.append(services.start_ollama(
                processes, folder, folder / "stores", str(binary), models))
            seen = json.loads((folder / "stores" / "ollama_home"
                               / "seen.json").read_text())
            assert seen["args"] == ["serve"]
            assert seen["env"]["OLLAMA_MODELS"] == str(models)
            assert seen["env"]["OLLAMA_NOPRUNE"] == "1"
            assert "OLLAMA_KV_CACHE_TYPE" not in seen["env"]
            assert (folder / "ollama.log").exists()
        assert urls[0] != urls[1] and all(map(services.answers, urls))
    finally:
        processes.stop_all()
    assert not any(map(services.answers, urls))


def test_a_port_another_server_answers_on_is_not_taken(tmp_path):
    """Our server failed to bind; another's answered there: the log says
    whose port it is."""
    import http.server
    import threading

    other = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), http.server.SimpleHTTPRequestHandler)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    taken = other.server_address[1]
    ports = iter([taken, services.free_port()])
    log = tmp_path / "x.log"
    processes = services.Processes()

    def start(port, mode):
        script = ("import sys, time, http.server\n"
                  f"port = {port}\n"
                  "try:\n"
                  "    s = http.server.HTTPServer(('127.0.0.1', port),"
                  " http.server.SimpleHTTPRequestHandler)\n"
                  "except OSError: time.sleep(3); sys.exit(1)\n"
                  "print(f'Listening on 127.0.0.1:{port}', flush=True)\n"
                  "s.serve_forever()\n")
        return processes.start([sys.executable, "-c", script], tmp_path,
                               log, dict(os.environ), mode), \
            f"http://127.0.0.1:{port}"

    try:
        url = services.on_a_free_port(
            processes, start, lambda u: services.answers(u + "/"), "x",
            log, 30, ports=lambda: next(ports))
        assert url != f"http://127.0.0.1:{taken}"
    finally:
        processes.stop_all()
        other.shutdown()


def test_a_port_taken_meanwhile_is_tried_again(tmp_path):
    """Eight jobs on one node pick free ports at once: another can take
    one between the look and the bind. The server dies; a new port."""
    binary, models = tmp_path / "bin" / "ollama", tmp_path / "models"
    binary.parent.mkdir()
    (models / "manifests").mkdir(parents=True)
    binary.write_text(SERVER.replace(
        "import http.server, json, os, sys\n",
        "import http.server, json, os, sys\n"
        f"mark = {str(tmp_path / 'once')!r}\n"
        "if not os.path.exists(mark):\n"
        "    open(mark, 'w').close(); sys.exit('address already in use')\n"))
    binary.chmod(0o755)
    processes = services.Processes()
    try:
        url = services.start_ollama(processes, tmp_path, tmp_path / "s",
                                    str(binary), models)
        assert services.answers(url)
        assert "address already in use" in (tmp_path / "ollama.log"
                                            ).read_text()
    finally:
        processes.stop_all()


# -- Neo4j --------------------------------------------------------------------

@pytest.mark.parametrize("how", [{"docker": "neo4j:x"},
                                 {"singularity": "~/neo4j.sif"}])
def test_the_databases_password_is_in_no_command(tmp_path, monkeypatch,
                                                 how):
    """Every user of a machine can read every command line."""
    seen = {}

    class Recorder:
        def start(self, command, cwd, log, env, mode="w"):
            seen.update(command=command, env=env)
            file = tmp_path / "neo4j" / "env"
            if file.exists():
                seen["file"] = (file.read_text(),
                                file.stat().st_mode & 0o777)
            return SimpleNamespace(poll=lambda: None)

    monkeypatch.setattr(services, "wait_for", lambda *a: None)
    found = services.start_neo4j(Recorder(), tmp_path, tmp_path, how)
    password, port = found["NEO4J_PASSWORD"], found["NEO4J_URI"][-5:]
    assert len(password) == 32 and password not in " ".join(seen["command"])
    if "docker" in how:
        assert f"127.0.0.1:{port}:7687" in seen["command"]
        text, mode = seen["file"]
        assert f"NEO4J_AUTH=neo4j/{password}\n" in text and mode == 0o600
        assert not (tmp_path / "neo4j" / "env").exists()
    else:
        for prefix in ("SINGULARITYENV_", "APPTAINERENV_"):
            assert seen["env"][prefix + "NEO4J_AUTH"] \
                == f"neo4j/{password}"
            assert seen["env"][
                prefix + "NEO4J_server_bolt_listen__address"].endswith(port)
        assert seen["command"][0] == "singularity"
        assert str(Path.home() / "neo4j.sif") in seen["command"]
    other = services.start_neo4j(Recorder(), tmp_path, tmp_path, how)
    assert other["NEO4J_PASSWORD"] != password


# -- what a job runs on -------------------------------------------------------

SMI = ("0, GPU-aaa, NVIDIA RTX A4000, 570.1, 16376 MiB, 4 MiB\n"
       "1, GPU-bbb, NVIDIA RTX A4000, 570.1, 16376 MiB, 9000 MiB\n")


@pytest.mark.parametrize("visible, ids", [
    (None, ["GPU-aaa", "GPU-bbb"]), ("1", ["GPU-bbb"]),
    ("GPU-aaa", ["GPU-aaa"]), ("", [])])
def test_a_job_names_its_own_gpu(monkeypatch, visible, ids):
    """``nvidia-smi`` lists the node's; the job has those Slurm gave."""
    if visible is None:
        monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    else:
        monkeypatch.setenv("CUDA_VISIBLE_DEVICES", visible)
    found = services.gpus(lambda *command: SMI)
    assert [g["uuid"] for g in found] == ids


def test_the_machine_is_recorded(monkeypatch):
    monkeypatch.setenv("SLURM_JOB_ID", "77")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0")
    monkeypatch.setattr(services.sys, "platform", "linux")
    monkeypatch.setattr(services.platform, "machine", lambda: "x86_64")
    found = services.hardware(lambda *command: SMI)
    assert found["kind"] == {"platform": "linux-x86_64",
                             "gpu": "NVIDIA RTX A4000"}
    assert found["slurm"]["SLURM_JOB_ID"] == "77" and found["host"]
    assert found["gpus"][0]["driver_version"] == "570.1"
    # A machine without the tool is asked, and has none.
    assert services._run("no-such-program") == ""
    # No GPU at all is a kind too: not a GPU's.
    assert services.hardware(lambda *command: "")["kind"]["gpu"] is None


# -- the judge window's kernel ------------------------------------------------

@pytest.mark.parametrize("leaks", [False, True])
def test_the_judges_kernel_log_is_private_and_searched(
        tmp_path, monkeypatch, key_file, leaks):
    import run_grid_judge

    seen = []

    def judge(command, **options):
        seen.append(command)
        return subprocess.CompletedProcess(
            command, run_grid_judge.run_grid.NOT_APPROVED
            if len(seen) == 1 else 0)

    def start_kernel(processes, folder, work, config, env):
        (folder / "kernel.log").write_text(
            env["AZURE_API_KEY"] if leaks else "fine")
        return "http://127.0.0.1:1"

    monkeypatch.setattr(run_grid_judge.subprocess, "run", judge)
    monkeypatch.setattr(services, "start_kernel", start_kernel)
    monkeypatch.setattr(services, "kernel_config", lambda *a: None)
    old = os.umask(0o022)
    try:
        status = run_grid_judge.main([
            "--root", str(tmp_path / "grid"), "--window", "w1", "--approve",
            "gpt-5.4:1", "--env-file", str(key_file)])
    finally:
        os.umask(old)
    folder = tmp_path / "grid" / "judge_kernel" / "w1"
    assert folder.stat().st_mode & 0o077 == 0
    assert (folder / "kernel.log").stat().st_mode & 0o077 == 0
    assert (status == 0) is not leaks and len(seen) == 2

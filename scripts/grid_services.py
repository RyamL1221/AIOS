"""What one grid cell starts for itself (NeurIPS Subtask 23a;
docs/FULL_GRID.md, "On iLab"): a model server, a Neo4j database and a
kernel, each on a free port of 127.0.0.1 and with its files in the job's
folder, so that two jobs on one machine share nothing but read-only
inputs (the checkouts, the venvs, the models).

Also how the key reaches a job: ``read_keys`` takes it from one file that
only its owner can read, and ``find_keys`` looks for it afterwards in
everything the job wrote.
"""
import json
import os
import platform
import re
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

AIOS = Path(__file__).resolve().parents[1]
CEREBRUM = AIOS.parent / "Cerebrum"
NEO4J_IMAGE = "neo4j:5.26.33-community"
# What the shared container ran with until Subtask 23a.
NEO4J_SETTINGS = {
    "NEO4J_server_memory_heap_max__size": "2G",
    "NEO4J_server_memory_pagecache_size": "1G",
    "NEO4J_server_http_enabled": "false",
    "NEO4J_server_https_enabled": "false",
    "NEO4J_dbms_usage__report_enabled": "false",
}
# Names whose values are credentials: no child inherits them from the
# shell that started the job.
SECRET_NAME = re.compile(
    r"KEY|TOKEN|SECRET|PASSW|CREDENTIAL|^(AZURE|OPENAI|ANTHROPIC|NEO4J)_",
    re.IGNORECASE)


class ServiceError(Exception):
    """A service of the job did not start."""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def answers(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=2).read()
        return True
    except OSError:
        return False


def direct(env) -> Dict[str, str]:
    """The variables that keep a proxy from being asked for this machine's
    own services: the job's, its children's and the driver's calls."""
    given = env.get("no_proxy") or env.get("NO_PROXY") or ""
    hosts = [h for h in given.split(",")
             if h and h not in ("127.0.0.1", "localhost")]
    value = ",".join([*hosts, "127.0.0.1", "localhost"])
    return {"no_proxy": value, "NO_PROXY": value}


def clean_env(**extra: str) -> Dict[str, str]:
    """This process's environment without credentials, with ``extra``.
    No child reads a ``.env`` by itself: what it needs is given to it."""
    env = {k: v for k, v in os.environ.items() if not SECRET_NAME.search(k)}
    return {**env, **direct(env), "PYTHON_DOTENV_DISABLED": "1",
            "PYTHONDONTWRITEBYTECODE": "1", **extra}


# -- the key ------------------------------------------------------------------

def read_keys(path: Path) -> Dict[str, str]:
    """The variables of a key file that only its owner can read."""
    from dotenv import dotenv_values

    path = Path(path).expanduser()
    if not path.exists():
        raise ServiceError(f"no key file {path}")
    seen = path.stat()
    if seen.st_uid != os.getuid():
        raise ServiceError(f"{path} belongs to another user")
    if stat.S_IMODE(seen.st_mode) & 0o077:
        raise ServiceError(f"{path} can be read by others: "
                           f"chmod 600 {path}")
    found = {k: v for k, v in dotenv_values(path).items() if v}
    if not any(SECRET_NAME.search(k) for k in found):
        raise ServiceError(f"{path} holds no key")
    # The job's database is its own.
    return {k: v for k, v in found.items() if not k.startswith("NEO4J_")}


def secret_values(*sources: Dict[str, str]) -> List[str]:
    """The values worth looking for: a credential of 8 characters or
    more. An address or an API version is none."""
    return sorted({v for env in sources for k, v in env.items()
                   if re.search(r"KEY|TOKEN|SECRET|PASSW", k, re.IGNORECASE)
                   and len(v) >= 8})


def find_keys(folder: Path, values: List[str],
              only: Optional[str] = None) -> List[str]:
    """The files under ``folder`` (or its one file ``only``) that hold
    one of ``values``, and those that could not be searched."""
    if not values:
        return []
    wanted = [v.encode() for v in values]
    longest = max(map(len, wanted))
    found = []
    found_in = [Path(folder) / only] if only else Path(folder).rglob("*")
    for path in sorted(p for p in found_in
                       if p.is_file() and not p.is_symlink()):
        tail, name = b"", str(path.relative_to(folder))
        try:
            with open(path, "rb") as handle:
                while block := handle.read(1 << 22):
                    text = tail + block
                    if any(v in text for v in wanted):
                        found.append(name)
                        break
                    tail = text[-longest:]
        except FileNotFoundError:
            continue
        except OSError:
            found.append(f"{name} (cannot be read)")
    return found


# -- processes ----------------------------------------------------------------

class Processes:
    """The job's children, each in a process group of its own, so that
    stopping one stops what it started."""

    def __init__(self, note: Optional[Path] = None):
        self.running: List[subprocess.Popen] = []
        self.note = note  # where the groups are written down

    def start(self, command: List[str], cwd: Path, log: Path,
              env: Dict[str, str], mode: str = "w") -> subprocess.Popen:
        with open(log, mode) as handle:
            process = subprocess.Popen(
                [str(c) for c in command], cwd=cwd, stdout=handle,
                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env=env, start_new_session=True)
        self.running.append(process)
        self._write()
        return process

    def _write(self) -> None:
        if self.note is not None:
            self.note.write_text(json.dumps(
                [p.pid for p in self.running]) + "\n")

    def stop(self, process: subprocess.Popen) -> None:
        for sig, wait in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
            try:
                os.killpg(process.pid, sig)
            except (ProcessLookupError, PermissionError):
                break
            try:
                process.wait(wait)
            except subprocess.TimeoutExpired:
                continue
            # The group can outlive its leader.
            time.sleep(0.2)
        process.wait()
        if process in self.running:
            self.running.remove(process)
            self._write()

    def stop_all(self) -> None:
        for process in list(reversed(self.running)):
            self.stop(process)


# Tries of a service whose port was taken between the look and the bind.
TRIES = 3


# What each server writes once it listens; the port follows.
LISTENING = re.compile(r"(Listening on|Uvicorn running on|Bolt enabled on)"
                       r" \S*?:(\d+)")


def owns(log: Path, port: int, since: int) -> bool:
    """Whether the server whose log this is says it listens on ``port``,
    in what it wrote after ``since``."""
    try:
        with open(log, "rb") as handle:
            handle.seek(since)
            text = handle.read().decode(errors="replace")
    except OSError:
        return False
    return any(int(m.group(2)) == port for m in LISTENING.finditer(text))


def on_a_free_port(processes: Processes, start, ready, what: str,
                   log: Path, seconds: float, ports=None,
                   claims: bool = True):
    """``start(port)`` until its server answers and its log says the port
    is its own: one that dies (another took its port) is started again on
    a new one; another's server answering there is not taken for it.
    Returns ``start``'s result."""
    for attempt in range(TRIES):
        port = (ports or free_port)()
        since = log.stat().st_size if attempt and log.exists() else 0
        process, found = start(port, "w" if attempt == 0 else "a")
        try:
            wait_for(lambda: ready(found) and (
                not claims or owns(log, port, since)), process, what, log,
                seconds)
            return found
        except ServiceError as e:
            processes.stop(process)
            if attempt == TRIES - 1 or "died" not in str(e):
                raise


def wait_for(ready, process: subprocess.Popen, what: str, log: Path,
             seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while not ready():
        if process.poll() is not None:
            raise ServiceError(f"{what} died: see {log.name}")
        if time.monotonic() > deadline:
            raise ServiceError(f"{what} did not start: see {log.name}")
        time.sleep(0.5)
    if process.poll() is not None:
        # Something else answers on the port.
        raise ServiceError(f"{what} died: see {log.name}")


# -- the model server ---------------------------------------------------------

def start_ollama(processes: Processes, folder: Path, work: Path,
                 binary: str, models: Path) -> str:
    """Ollama of the job's own; returns its address. It needs no root: the
    unpacked release's ``bin/ollama``. Its HOME (a key pair, a cache) is
    in the job's folder; it reads the shared models and never prunes
    them."""
    where = shutil.which(os.path.expanduser(binary))
    if where is None:
        raise ServiceError(f"no Ollama at {binary}")
    models = Path(models).expanduser()
    if not (models / "manifests").is_dir():
        raise ServiceError(f"no Ollama models under {models}")
    home = work / "ollama_home"
    home.mkdir(parents=True, exist_ok=True)
    # None of the launching shell's own settings: the probe's had none.
    env = {k: v for k, v in clean_env().items()
           if not k.startswith("OLLAMA_")}

    def start(port, mode):
        url = f"http://127.0.0.1:{port}"
        return processes.start(
            [where, "serve"], home, folder / "ollama.log", {
                **env, "HOME": str(home), "OLLAMA_HOST": url[7:],
                "OLLAMA_MODELS": str(models), "OLLAMA_NOPRUNE": "1",
                "OLLAMA_NUM_PARALLEL": "1", "OLLAMA_KEEP_ALIVE": "24h"},
            mode), url

    return on_a_free_port(processes, start,
                          lambda url: answers(url + "/api/version"),
                          "Ollama", folder / "ollama.log", 120)


# -- Neo4j --------------------------------------------------------------------

def neo4j_command(how: Dict[str, str], port: int, data: Path, env_file: Path
                  ) -> List[str]:
    """The database's command; the password is in ``env_file`` (Docker) or
    in the environment (Singularity), never in the command, which every
    user of the machine can read."""
    if "docker" in how:
        return ["docker", "run", "--rm", "--name", f"grid-neo4j-{port}",
                "-p", f"127.0.0.1:{port}:7687", "--env-file",
                str(env_file), how["docker"]]
    binary = how.get("binary", "singularity")
    # The image's own entry point sets the password and the settings; it
    # writes its conf directory, so a throwaway layer is laid over the
    # read-only image.
    return [binary, "exec", "--cleanenv", "--no-home", "--writable-tmpfs",
            "--pwd", "/var/lib/neo4j",
            "--bind", f"{data}/data:/data,{data}/logs:/logs",
            os.path.expanduser(how["singularity"]),
            "/startup/docker-entrypoint.sh", "neo4j"]


def start_neo4j(processes: Processes, folder: Path, work: Path,
                how: Dict[str, str]) -> Dict[str, str]:
    """A database of the job's own; returns the variables that name it."""
    password = secrets.token_hex(16)
    data = work / "neo4j"
    for name in ("data", "logs"):
        (data / name).mkdir(parents=True, exist_ok=True)
    env_file = data / "env"

    def start(port, mode):
        settings = {**NEO4J_SETTINGS, "NEO4J_AUTH": f"neo4j/{password}"}
        env = clean_env()
        if "docker" in how:
            env_file.touch(mode=0o600)
            env_file.write_text("".join(f"{k}={v}\n"
                                        for k, v in settings.items()))
        else:
            settings["NEO4J_server_bolt_listen__address"] = \
                f"127.0.0.1:{port}"
            # Both spellings: Apptainer is Singularity's later name.
            for prefix in ("SINGULARITYENV_", "APPTAINERENV_"):
                env.update({prefix + k: v for k, v in settings.items()})
        process = processes.start(neo4j_command(how, port, data, env_file),
                                  work, folder / "neo4j.log", env, mode)
        return process, {"NEO4J_URI": f"bolt://127.0.0.1:{port}",
                         "NEO4J_USER": "neo4j", "NEO4J_PASSWORD": password}

    try:
        # Docker binds the host's port itself, and fails at once if it is
        # taken; the log names the container's.
        return on_a_free_port(processes, start, _bolt, "Neo4j",
                              folder / "neo4j.log", 300,
                              claims="docker" not in how)
    finally:
        env_file.unlink(missing_ok=True)


def _bolt(env: Dict[str, str]) -> bool:
    from neo4j import GraphDatabase
    from neo4j.exceptions import DriverError, Neo4jError

    try:
        with GraphDatabase.driver(
                env["NEO4J_URI"], auth=(env["NEO4J_USER"],
                                        env["NEO4J_PASSWORD"])) as driver:
            # Not a query: the driver repeats one for half a minute.
            driver.verify_connectivity()
        return True
    except (DriverError, Neo4jError, OSError):
        return False


# -- the kernel ---------------------------------------------------------------

def kernel_config(work: Path, mode: List[str], models: List[str],
                  ollama: str) -> Path:
    """The cell's own config file: the committed example in the cell's
    mode, with the grid's models, the job's model server, and every store
    in the job's folder. It holds no key: the example has none."""
    import yaml

    path = work / "config.yaml"
    shutil.copyfile(AIOS / "aios" / "config" / "config.yaml.example", path)
    done = subprocess.run(
        [sys.executable, str(AIOS / "scripts/set_memory_mode.py"),
         str(path), *mode], cwd=AIOS, capture_output=True, text=True,
        env=clean_env())
    if done.returncode:
        raise ServiceError(f"set_memory_mode: {done.stderr[-500:]}")
    config = yaml.safe_load(path.read_text())
    config["llms"]["models"] = [
        {"name": name, "backend": backend,
         **({"hostname": ollama} if backend == "ollama" else {})}
        for name, _, backend in (m.rpartition(":") for m in models)]
    memory = config["memory"]
    memory["embedding"]["ollama_base_url"] = ollama
    memory["tombstones_path"] = str(work / "kernel" / "tombstones.sqlite")
    config["tool"]["mcp_server_script_path"] = str(
        AIOS / config["tool"]["mcp_server_script_path"])
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    return path


def local_env(work: Path, **extra: str) -> Dict[str, str]:
    """Every place a child would otherwise write in the home directory or
    the system's temporary one, set to the job's folder."""
    for name in ("tmp", "kernel", "mem0"):
        (work / name).mkdir(parents=True, exist_ok=True)
    return clean_env(TMPDIR=str(work / "tmp"), MEM0_DIR=str(work / "mem0"),
                     AIOS_STATE_DIR=str(work / "kernel"), **extra)


def start_kernel(processes: Processes, folder: Path, work: Path,
                 config: Path, env: Dict[str, str]) -> str:
    """A kernel of the job's own; returns its address. Its working
    directory is the job's, where its relative stores and logs go."""
    # The network guard (a dry run) sees asyncio's sockets, not uvloop's.
    loop = ["--loop", "asyncio"] if env.get("AIOS_NETWORK_GUARD") else []
    def start(port, mode):
        return processes.start(
            [AIOS / ".venv/bin/python", "-m", "uvicorn", "--app-dir", AIOS,
             "runtime.launch:app", "--host", "127.0.0.1", "--port",
             str(port), *loop], work / "kernel", folder / "kernel.log",
            {**env, "AIOS_KERNEL_CONFIG": str(config)}, mode), \
            f"http://127.0.0.1:{port}"

    return on_a_free_port(processes, start,
                          lambda url: answers(url + "/status"),
                          "the kernel", folder / "kernel.log", 600)


# -- what the job runs on -----------------------------------------------------

def _run(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True,
                              timeout=30).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def gpus(output=_run, every: bool = False) -> List[Dict[str, str]]:
    """The job's GPUs. ``nvidia-smi`` may list the node's others too:
    those ``CUDA_VISIBLE_DEVICES`` leaves out are dropped, unless
    ``every``."""
    names = ("index", "uuid", "name", "driver_version", "memory.total",
             "memory.used")
    rows = [dict(zip(names, (f.strip() for f in line.split(","))))
            for line in output(
                "nvidia-smi", "--query-gpu=" + ",".join(names),
                "--format=csv,noheader").splitlines() if "," in line]
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None and not every:
        mine = [v.strip() for v in visible.split(",")]
        rows = [r for r in rows if r["index"] in mine
                or any(v and r["uuid"].startswith(v) for v in mine)]
    return rows


def hardware(output=_run) -> Dict[str, Any]:
    """The host, and in ``kind`` what every cell of one grid must share:
    the platform and the GPU's name."""
    found = gpus(output)
    chip = (output("sysctl", "-n", "machdep.cpu.brand_string")
            if sys.platform == "darwin" else None)
    return {
        "kind": {"platform": f"{sys.platform}-{platform.machine()}",
                 "gpu": chip or ", ".join(g["name"] for g in found)
                 or None},
        "host": socket.gethostname(), "os": platform.platform(),
        "python": platform.python_version(), "cpus": os.cpu_count(),
        "gpus": found,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "slurm": {k: os.environ.get(k) for k in (
            "SLURM_JOB_ID", "SLURM_JOB_PARTITION", "SLURM_JOB_NODELIST",
            "SLURM_RESTART_COUNT")}}

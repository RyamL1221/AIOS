"""The full grid's driver (NeurIPS Subtask 23a; docs/FULL_GRID.md, "Build
order"): option (c)'s cells in the decided order, one at a time.

    .venv/bin/python scripts/run_grid.py --role grid --prefix g1
    .venv/bin/python scripts/run_grid.py --role grid --statement

The cells, their commands, what they are expected to cost and what counts
as finished are Cerebrum's ``benchmarks/shared_memory/grid.py``; the
machine and the model server are ``grid_host.py``. This file decides what
runs next and when to stop.

**It never judges.** Every cell runs ``--no-judge``; the judge window is
``grid_judge.py``, after the last cell, with an approval of its own.

**It never spends without a yes.** It prints the cost and time statement,
then stops (exit 3) at the first cell that calls Azure unless
``GRID_SPEND_APPROVED`` names its stage and a ceiling in dollars, as in
``core:320`` (several: ``v1:300,core:320``). What each trial spent is
written to the stage's ledger; a cell stops before a user that could take
it past the ceiling. ``--free-only`` runs the free cells and passes over
the paid.

**Roles.** ``grid`` needs the pre-registration: both repositories' code
at the tag ``TAG``. ``check`` runs one named free cell on any commit, in
a folder of its own. ``dry_run`` runs on CI's stub server only, with the
network guard loaded and a stub in place of every paid model. A folder
belongs to the role, the code, the config and the model server it was
started with; anything else is refused.

**A finished cell is not run again**, and only a finished cell is
skipped: one with ``cell.json``, written after its results, its kernel
log, the machine and the model server all passed, whose results are the
bytes that passed. A cell that fails any check is moved to ``set_aside``
with its reasons and runs again only on ``--rerun NAME``. One that was
interrupted runs again by itself. Two set aside in a row stop the run,
and so does anything that would spoil the next cell too: battery power, a
closed lid, a full disk, another client on the model server, refused
calls, changed code.

Run it detached, on power, the lid open:

    nohup caffeinate -dims .venv/bin/python scripts/run_grid.py \\
        --role grid --prefix g1 >> ../Cerebrum/results/grid/driver.log 2>&1 &
"""
import argparse
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grid_host  # noqa: E402

AIOS = Path(__file__).resolve().parents[1]
CEREBRUM = AIOS.parent / "Cerebrum"
CONFIG = AIOS / "aios" / "config" / "config.yaml"
KERNEL_URL = "http://localhost:8000"
TAG = "neurips-grid-prereg"
# What the cells run on; documents, tests and the analysis may change.
CODE = {
    "harness": (CEREBRUM, [
        "cerebrum", "benchmarks/shared_memory", "requirements-lock.txt",
        ":(exclude)benchmarks/shared_memory/grid_analysis.py",
        ":(exclude)benchmarks/shared_memory/grid_judge.py",
        ":(exclude)benchmarks/shared_memory/extractor_test.py",
        ":(exclude)benchmarks/shared_memory/lme_*",
        ":(exclude)benchmarks/shared_memory/*.md"]),
    "kernel": (AIOS, [
        "aios", "runtime", "scripts/set_memory_mode.py",
        "scripts/run_grid.py", "scripts/grid_host.py",
        "requirements-lock.txt",
        ":(exclude)aios/config/config.yaml.example"]),
}
# Exit statuses.
DONE, REFUSED, NOT_APPROVED, STOPPED, CEILING = 0, 1, 3, 7, 4
# The harness's own.
HARNESS_CEILING, HARNESS_FAILED_TRIAL = 4, 5
WATCH_SECONDS = 5.0
IN_A_ROW = 2
# The config the cells' kernels are made from, kept where a driver that
# was killed, or a power cut, cannot lose it: never in the results.
BACKUP = Path.home() / ".aios_state" / "grid_config_backup.yaml"
DRY_MODELS = {"qwen": "qwen2.5:7b:ollama", "gpt4o": "stub-gpt-4o:ollama",
              "llama": "llama3.1:8b:ollama"}
DRY_EXTRACTOR = "ollama/stub-extractor"

# Lines of a kernel log. A memory request in a cell whose agents keep
# their own memory, and a chat turn stored by a v2 kernel, spoil the cell;
# a refused or dropped model call does too, and stops the run.
MEMORY_OPS = re.compile(
    r"add_memory: agent=|retrieve_memory result|Injection pipeline|"
    r"Stored conversation memory|Injected [0-9]+ memories|"
    r"MEMORY QUERY RECEIVED|forget_memory: agent=|list_memory: agent=")
STORED_TURN = re.compile(r"Stored conversation memory")
PROVIDER_ERRORS = re.compile(
    r"litellm\.([A-Za-z]+Error|Timeout)|AzureException|"
    r"Error code: [45][0-9][0-9]|RateLimitError|BadGatewayError|"
    r"APIConnectionError|APITimeoutError")
LOCAL_CALLS = re.compile(
    r"Starting processing for (\d+) tasks on model '([^']+)'")


class Stop(Exception):
    """End the run now: ``status`` and why."""

    def __init__(self, why: str, status: int = STOPPED):
        super().__init__(why)
        self.status = status


def say(text: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)


def same_code(commits: Dict[str, str]) -> List[str]:
    """The repositories whose working tree's code differs from
    ``commits``."""
    return [name for name, (repo, paths) in CODE.items()
            if git(repo, "diff", "--quiet", commits[name], "--",
                   *paths).returncode != 0]


def approvals(text: str) -> Dict[str, float]:
    """``GRID_SPEND_APPROVED`` as ``{stage: dollars}``; anything else in
    it is refused, not read around."""
    out = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        match = re.fullmatch(r"(v1|core|rest):(\d+(?:\.\d+)?)", part)
        if not match or float(match.group(2)) <= 0:
            raise Stop(f"GRID_SPEND_APPROVED: {part!r} is not STAGE:DOLLARS",
                       REFUSED)
        out[match.group(1)] = float(match.group(2))
    return out


def log_problems(text: str, cell: dict) -> Dict[str, List[str]]:
    """What a cell's kernel log says against it: ``cell`` problems spoil
    the cell, ``run`` problems the next one too."""
    found: Dict[str, List[str]] = {"cell": [], "run": []}
    if cell["locus"] != "kernel":
        ops = len(MEMORY_OPS.findall(text))
        if ops:
            found["cell"].append(f"{ops} memory operations in a kernel with "
                                 "memory off")
    elif cell["block"] != "v1":
        turns = len(STORED_TURN.findall(text))
        if turns:
            found["cell"].append(f"{turns} chat turns stored by the kernel")
    refused = [line for line in text.splitlines()
               if PROVIDER_ERRORS.search(line)]
    if refused:
        found["run"].append(f"{len(refused)} lines of refused or dropped "
                            f"model calls: {refused[0][:200]}")
    return found


def local_generations(text: str, local_models: List[str]) -> int:
    """The chat calls the kernel sent to the local server."""
    return sum(int(n) for n, name in LOCAL_CALLS.findall(text)
               if name in local_models)


class Processes:
    """The kernel and the harness of one cell, each in a process group of
    its own, so that stopping one stops what it started."""

    def __init__(self, dry: bool):
        self.dry = dry
        self.running: List[subprocess.Popen] = []

    def _start(self, command, cwd, log: Path, env) -> subprocess.Popen:
        with open(log, "w") as handle:
            process = subprocess.Popen(
                command, cwd=cwd, stdout=handle, stderr=subprocess.STDOUT,
                env=env, start_new_session=True)
        self.running.append(process)
        return process

    def stop(self, process: subprocess.Popen) -> None:
        for sig, wait in ((signal.SIGTERM, 30), (signal.SIGKILL, 10)):
            try:
                os.killpg(process.pid, sig)
            except ProcessLookupError:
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

    def stop_all(self) -> None:
        for process in list(reversed(self.running)):
            self.stop(process)

    def kernel(self, log: Path) -> subprocess.Popen:
        if _answers(KERNEL_URL + "/status"):
            raise Stop("port 8000 is in use: stop that process first",
                       REFUSED)
        loop = ["--loop", "asyncio"] if self.dry else []
        process = self._start(
            [str(AIOS / ".venv/bin/python"), "-m", "uvicorn",
             "runtime.launch:app", "--host", "127.0.0.1", "--port", "8000",
             *loop], AIOS, log, dict(os.environ))
        deadline = time.monotonic() + 600
        while not _answers(KERNEL_URL + "/status"):
            if process.poll() is not None:
                raise Stop(f"the kernel died: see {log}")
            if time.monotonic() > deadline:
                raise Stop(f"the kernel did not start: see {log}")
            time.sleep(1)
        return process

    def harness(self, args: List[str], log: Path, stores: Path
                ) -> subprocess.Popen:
        env = dict(os.environ, AIOS_ROOT=str(AIOS),
                   CEREBRUM_NATIVE_MEMORY_DIR=str(stores / "native"),
                   CEREBRUM_REPLICATED_MEMORY_DIR=str(stores
                                                      / "replicated"))
        if not self.dry:
            env.update(_dotenv(AIOS / ".env"))
        return self._start(
            [str(CEREBRUM / ".venv/bin/python"), "-m",
             "benchmarks.shared_memory.run_evaluation", *args],
            CEREBRUM, log, env)


def _group_alive(pid: int) -> bool:
    if pid == os.getpid():
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return False  # the number is another user's process now


def _answers(url: str) -> bool:
    try:
        urllib.request.urlopen(url, timeout=2).read()
        return True
    except OSError:
        return False


def _dotenv(path: Path) -> Dict[str, str]:
    """The kernel's credentials for the agents that call Azure
    themselves, read as ``set -a; . .env`` reads them."""
    text = subprocess.run(
        ["bash", "-c", 'set -a; . "$0"; env -0', str(path)],
        capture_output=True, env={"PATH": os.environ["PATH"]}).stdout
    pairs = (item.split("=", 1) for item in text.decode().split("\0")
             if "=" in item)
    return {k: v for k, v in pairs if k not in ("PATH", "PWD", "SHLVL",
                                                "_")}


class Grid:
    """One launch of the driver over one folder."""

    def __init__(self, root: Path, role: str, prefix: str, plan: List[dict],
                 host: grid_host.Host, approved: Dict[str, float],
                 processes=None, users: Optional[int] = None,
                 rerun: Optional[List[str]] = None, free_only: bool = False):
        self.root, self.role, self.prefix = Path(root), role, prefix
        self.plan, self.host, self.approved = plan, host, approved
        self.processes = processes or Processes(role == "dry_run")
        self.users, self.rerun = users, set(rerun or ())
        self.free_only = free_only
        self.frozen: Dict[str, Any] = {}
        self.recover()
        self.saved = CONFIG.read_bytes() if CONFIG.exists() else b""

    # -- after a launch that did not end ------------------------------------

    def recover(self) -> None:
        """Refuse to start beside an earlier launch's processes, and put
        the config back that a killed launch left changed."""
        running = self.root / "running.json"
        if running.exists():
            alive = [pid for pid in json.loads(running.read_text())
                     if _group_alive(pid)]
            if alive:
                raise Stop(f"an earlier launch still runs (process groups "
                           f"{alive}): stop it first", REFUSED)
        path = self.root / "grid.json"
        if not (path.exists() and BACKUP.exists() and CONFIG.exists()):
            return
        wanted = json.loads(path.read_text())["config_sha256"]
        if sha256(CONFIG) != wanted and sha256(BACKUP) == wanted:
            CONFIG.write_bytes(BACKUP.read_bytes())
            say("config.yaml restored: an earlier launch did not end")

    def note_running(self) -> None:
        (self.root / "running.json").write_text(json.dumps(
            [os.getpid(), *(p.pid for p in self.processes.running)]) + "\n")

    # -- what a folder is bound to ------------------------------------------

    def freeze(self) -> None:
        """Bind the folder to its role, code, config, model server and
        plan at its first launch, and refuse a later one that differs."""
        path = self.root / "grid.json"
        models = sorted({m for c in self.plan for m in c["local_models"]})
        now = {
            "role": self.role, "users": self.users,
            "config_sha256": hashlib.sha256(self.saved).hexdigest(),
            "server": self.host.server(models),
            "plan": {c["name"]: c["sha256"] for c in self.plan}}
        if not path.exists():
            commits = {}
            for name, (repo, _) in CODE.items():
                commits[name] = git(repo, "rev-parse", "HEAD").stdout.strip()
            self.root.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(
                {**now, "commits": commits, "batch": {}}, indent=1) + "\n")
        self.frozen = json.loads(path.read_text())
        for key, value in now.items():
            if self.frozen[key] != value:
                raise Stop(f"{path}: this folder was started with another "
                           f"{key}: its cells and new ones are not one grid",
                           REFUSED)
        missing = [m for m, d in now["server"]["digests"].items() if not d]
        if missing and self.role != "dry_run":
            raise Stop(f"the model server lacks {missing}", REFUSED)
        self.check_code()

    def check_code(self) -> None:
        if self.role == "dry_run":
            return
        changed = same_code(self.frozen["commits"])
        if changed:
            raise Stop("the code the cells run on changed since the first "
                       f"cell ({', '.join(changed)}): its cells and new "
                       "ones are not comparable", REFUSED)

    def check_batch(self, runners: Dict[str, Any]) -> None:
        """The runner's batch size and load mode are the first cell's."""
        if "not checked" in runners:
            return
        known = self.frozen["batch"]
        for model, settings in runners.items():
            if known.setdefault(model, settings) != settings:
                raise Stop(
                    f"{model} loaded with {settings}, the first cell's with "
                    f"{known[model]}: free some memory and start again")
        (self.root / "grid.json").write_text(
            json.dumps(self.frozen, indent=1) + "\n")

    # -- a cell's state -----------------------------------------------------

    def folder(self, cell: dict) -> Path:
        return self.root / "cells" / cell["name"]

    def results(self, cell: dict) -> Path:
        return self.folder(cell) / f"results_{cell['method']}.json"

    def state(self, cell: dict) -> str:
        """``absent``, ``complete``, ``interrupted``, or why the cell was
        set aside."""
        folder = self.folder(cell)
        aside = self.root / "aside" / f"{cell['name']}.json"
        if not folder.exists():
            if aside.exists():
                return "set aside: " + "; ".join(
                    json.loads(aside.read_text())["why"])
            return "absent"
        mark = folder / "cell.json"
        if not mark.exists():
            return "interrupted"
        record = json.loads(mark.read_text())
        expected = {"role": self.role, "name": cell["name"],
                    "sha256": cell["sha256"], "users": cell["users"],
                    "commits": self.frozen["commits"]}
        for key, value in expected.items():
            if record.get(key) != value:
                return f"another cell's: its {key} differs"
        results = self.results(cell)
        if not results.exists() or sha256(results) != record["results"]:
            return "its results are not those that were checked"
        return "complete"

    def set_aside(self, cell: dict, why: List[str],
                  remember: bool = True) -> None:
        """Move a cell out of the way, never over another; with
        ``remember`` it does not run again by itself."""
        stamp = f"{datetime.now():%Y%m%dT%H%M%S%f}"
        to = self.root / "set_aside" / f"{cell['name']}_{stamp}"
        to.parent.mkdir(parents=True, exist_ok=True)
        if self.folder(cell).exists():
            shutil.move(str(self.folder(cell)), str(to))
            (to / "why.json").write_text(json.dumps(why, indent=1) + "\n")
        if remember:
            note = self.root / "aside" / f"{cell['name']}.json"
            note.parent.mkdir(parents=True, exist_ok=True)
            note.write_text(json.dumps({"why": why, "at": stamp}) + "\n")
        say(f"SET ASIDE {cell['name']}: {'; '.join(why)}")

    # -- running one --------------------------------------------------------

    def ledger(self, stage: str) -> Path:
        return self.root / f"spend_{stage}.jsonl"

    def harness_args(self, cell: dict, run_id: str) -> List[str]:
        args = list(cell["harness"])
        ceiling = self.approved.get(cell["stage"])
        args += ["--run-id", run_id, "--output", str(self.folder(cell)),
                 "--backend-ledger", str(self.ledger(cell["stage"])),
                 "--ledger-scope", "all",
                 "--ledger-estimate", str(cell["rate_usd"])]
        if cell["paid"] and ceiling is not None:
            args += ["--backend-ceiling", str(ceiling)]
        if any(a.startswith("--judge") for a in args) \
                or "--no-judge" not in args:
            raise Stop("a grid cell never judges", REFUSED)
        return args

    def set_mode(self, cell: dict) -> None:
        BACKUP.parent.mkdir(parents=True, exist_ok=True)
        BACKUP.touch(mode=0o600)
        BACKUP.write_bytes(self.saved)
        CONFIG.write_bytes(self.saved)
        done = subprocess.run(
            [str(AIOS / ".venv/bin/python"),
             str(AIOS / "scripts/set_memory_mode.py"), str(CONFIG),
             *cell["mode"]], cwd=AIOS, capture_output=True, text=True)
        if done.returncode:
            raise Stop(f"set_memory_mode: {done.stderr[-500:]}", REFUSED)

    def ready(self, cell: dict) -> None:
        """Everything that must hold before a cell starts."""
        found = self.host.machine_problems()
        foreign = self.host.foreign_models(cell["local_models"])
        if foreign:
            found.append(f"the model server holds {', '.join(foreign)}: "
                         "another client uses it")
        if found:
            raise Stop("no cell starts: " + "; ".join(found), REFUSED)
        self.check_code()

    def watch(self, process, cell: dict) -> List[str]:
        """Wait for the harness; what went wrong under it ends it."""
        while process.poll() is None:
            found = self.host.machine_problems()
            foreign = self.host.foreign_models(cell["local_models"])
            if foreign:
                found.append("another client loaded " + ", ".join(foreign))
            if found:
                self.processes.stop(process)
                return found
            time.sleep(WATCH_SECONDS)
        return []

    def run_cell(self, cell: dict) -> bool:
        """Run one cell and check it. True when it is complete; a problem
        the next cell would meet too raises ``Stop`` after the cell is
        set aside."""
        self.ready(cell)
        folder = self.folder(cell)
        folder.mkdir(parents=True)
        stamp = f"{datetime.now():%Y%m%d%H%M%S}"
        run_id = f"{self.prefix}-{stamp}--{cell['name']}"
        started = datetime.now(timezone.utc).isoformat()
        watch = self.host.machine.Watch()
        runners = self.host.prepare(cell["local_models"])
        self.check_batch(runners)
        self.set_mode(cell)
        kernel_log, harness_log = folder / "kernel.log", folder / "cell.log"
        stores = self.root / "stores" / run_id
        mark = self.host.ollama.mark()
        say(f"start {cell['name']} ({cell['users']} users, about "
            f"{cell['users'] * cell['seconds'] / 3600:.1f} h)")
        spoiled: List[str] = []
        try:
            self.processes.kernel(kernel_log)
            self.note_running()
            harness = self.processes.harness(
                self.harness_args(cell, run_id), harness_log, stores)
            self.note_running()
            spoiled = self.watch(harness, cell)
            status = harness.returncode
        finally:
            self.processes.stop_all()
            CONFIG.write_bytes(self.saved)
        text = kernel_log.read_text(errors="replace")
        logged = log_problems(text, cell)
        server = self.host.after(
            mark, cell["local_models"],
            local_generations(text, cell["local_models"]))
        over = watch.stop()
        why = spoiled + logged["run"] + logged["cell"] + server["problems"]
        if status == HARNESS_CEILING:
            why.append("stopped at the ceiling")
        elif status == HARNESS_FAILED_TRIAL:
            why.append("stopped at a failed trial")
        elif status and not spoiled:
            why.append(f"the harness ended with status {status}")
        why += self.check_results(cell)
        record = {
            "role": self.role, "name": cell["name"],
            "sha256": cell["sha256"], "users": cell["users"],
            "commits": self.frozen["commits"], "run_id": run_id,
            "started_at": started,
            "ended_at": datetime.now(timezone.utc).isoformat(),
            "machine": over, "free_gb": round(self.host.free_gb(), 1),
            "runners": runners, "server": server, "why": why}
        self.check_code_after(cell, why)
        if why:
            (folder / "cell_failed.json").write_text(
                json.dumps(record, indent=1) + "\n")
            self.set_aside(cell, why)
            if status == HARNESS_CEILING:
                raise Stop(f"{cell['name']}: the {cell['stage']} ceiling: "
                           "ask", CEILING)
            if spoiled or logged["run"] or server["problems"]:
                raise Stop(f"{cell['name']}: " + "; ".join(
                    spoiled + logged["run"] + server["problems"]))
            return False
        record["results"] = sha256(self.results(cell))
        # Last, and at once: a cell is complete when this file is there.
        partial = folder / "cell.json.partial"
        partial.write_text(json.dumps(record, indent=1) + "\n")
        partial.rename(folder / "cell.json")
        say(f"done {cell['name']}")
        return True

    def check_code_after(self, cell: dict, why: List[str]) -> None:
        if self.role != "dry_run" and same_code(self.frozen["commits"]):
            why.append("the code changed while it ran")

    def check_results(self, cell: dict) -> List[str]:
        """``grid.problems`` of the cell's results file."""
        path = self.results(cell)
        if not path.exists():
            return ["no results file"]
        command = ["check", "--cell", cell["name"], "--results", str(path),
                   "--users", str(cell["users"])]
        if self.role == "dry_run":
            command += ["--model", DRY_MODELS[cell["model"]],
                        "--extractor", DRY_EXTRACTOR]
        done = cerebrum(*command)
        if done.returncode == 0:
            return []
        return (done.stdout.strip() or done.stderr.strip()[-500:]
                or "its check failed").splitlines()

    # -- the run ------------------------------------------------------------

    def run(self) -> int:
        self.freeze()
        self.note_running()
        launches = self.root / "launches"
        used = launches.read_text().split() if launches.exists() else []
        if self.prefix in used:
            raise Stop(f"--prefix {self.prefix} was used by an earlier "
                       "launch (known issue 36)", REFUSED)
        with open(launches, "a") as handle:
            handle.write(self.prefix + "\n")
        in_a_row = finished = 0
        passed_over = []
        for cell in self.plan:
            state = self.state(cell)
            if state == "complete":
                finished += 1
                continue
            if state not in ("absent", "interrupted"):
                if cell["name"] not in self.rerun:
                    passed_over.append(f"{cell['name']}: {state}")
                    continue
                self.rerun.discard(cell["name"])
                (self.root / "aside" / f"{cell['name']}.json").unlink(
                    missing_ok=True)
            if cell["paid"] and self.role != "dry_run":
                if self.free_only:
                    passed_over.append(f"{cell['name']}: paid")
                    continue
                if cell["stage"] not in self.approved:
                    raise Stop(
                        f"{cell['name']} calls Azure and stage "
                        f"{cell['stage']} is not approved: no call was made "
                        "for it. After the user's yes, relaunch with "
                        f"GRID_SPEND_APPROVED={cell['stage']}:<dollars>",
                        NOT_APPROVED)
            if self.folder(cell).exists():
                self.set_aside(cell, [state], remember=False)
            if self.run_cell(cell):
                finished += 1
                in_a_row = 0
            else:
                in_a_row += 1
                if in_a_row == IN_A_ROW:
                    raise Stop(f"{IN_A_ROW} cells set aside in a row: look "
                               "before going on")
        say(f"{finished} of {len(self.plan)} cells complete")
        for line in passed_over:
            say(f"not run: {line}")
        return DONE if finished == len(self.plan) else STOPPED


def cerebrum(*args: str) -> subprocess.CompletedProcess:
    """Cerebrum's ``grid.py``, in its own venv."""
    return subprocess.run(
        [str(CEREBRUM / ".venv/bin/python"), "-m",
         "benchmarks.shared_memory.grid", *args], cwd=CEREBRUM,
        capture_output=True, text=True,
        env=dict(os.environ, AIOS_ROOT=str(AIOS)))


def load_plan(users: Optional[int] = None) -> List[dict]:
    done = cerebrum("plan", *(["--users", str(users)] if users else []))
    if done.returncode:
        raise Stop(f"grid plan: {done.stderr[-500:]}", REFUSED)
    return json.loads(done.stdout)


def dry(plan: List[dict]) -> List[dict]:
    """The plan on the stub server: every assistant and the extractor a
    local name, so that no command names a paid model."""
    out = []
    for cell in plan:
        cell = dict(cell, harness=list(cell["harness"]),
                    mode=list(cell["mode"]))
        h, m = cell["harness"], cell["mode"]
        h[h.index("--assistant-model") + 1] = DRY_MODELS[cell["model"]]
        h[h.index("--extractor") + 1] = DRY_EXTRACTOR
        m[m.index("--backend-llm") + 1] = DRY_EXTRACTOR
        if "azure" in " ".join(h + m):
            raise Stop(f"{cell['name']}: a dry run names Azure", REFUSED)
        out.append(cell)
    return out


# The kernel runs the venv's copy of the SDK: a stale one records no
# served model, and every cell would be run and refused. An iCloud
# conflict copy is an old file beside the current one (Subtask 20b).
PREFLIGHT = (
    ("the AIOS venv's Cerebrum copy is stale: reinstall it",
     ["-m", "pytest", "-q", "-p", "no:cacheprovider",
      "tests/environment/test_cerebrum_sdk_consistency.py"]),
    ("a conflict copy exists under the checkouts",
     ["scripts/check_conflict_copies.py"]),
)


def preflight() -> None:
    for why, command in PREFLIGHT:
        done = subprocess.run([str(AIOS / ".venv/bin/python"), *command],
                              cwd=AIOS, capture_output=True, text=True)
        if done.returncode:
            raise Stop(f"{why}: {done.stdout.strip()[-300:]}", REFUSED)


def check_role(args) -> None:
    """What each role must bring before anything else is read."""
    if args.role == "dry_run":
        guard = sys.modules.get("sitecustomize")
        if not getattr(guard, "_installed", False):
            raise Stop("a dry run needs the network guard loaded "
                       "(scripts/grid_dry_run.sh)", REFUSED)
        if not args.users:
            raise Stop("a dry run needs --users", REFUSED)
        return
    if args.users and args.role == "grid":
        raise Stop("--users is a dry run's or a check's", REFUSED)
    if args.role == "check" and not args.only:
        raise Stop("a check needs --only CELL", REFUSED)
    for repo, _ in CODE.values():
        if git(repo, "diff", "--quiet", "HEAD").returncode:
            raise Stop(f"{repo} has tracked changes", REFUSED)
    if args.role == "grid":
        for name, (repo, paths) in CODE.items():
            tagged = git(repo, "rev-parse", "--verify", "-q",
                         f"refs/tags/{TAG}^{{commit}}")
            if tagged.returncode:
                raise Stop(f"no tag {TAG} in {repo}: the grid's "
                           "pre-registration (Subtask 23) comes first",
                           REFUSED)
            if git(repo, "diff", "--quiet", tagged.stdout.strip(), "--",
                   *paths).returncode:
                raise Stop(f"{repo}: its code is not {TAG}'s", REFUSED)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--role", required=True,
                        choices=("grid", "check", "dry_run"))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--prefix")
    parser.add_argument("--only", action="append",
                        help="run these cells only (a check, a dry run)")
    parser.add_argument("--users", type=int)
    parser.add_argument("--rerun", action="append", metavar="CELL")
    parser.add_argument("--free-only", action="store_true")
    parser.add_argument("--statement", action="store_true",
                        help="print the cost and time statement and stop")
    args = parser.parse_args(argv)
    root = args.root or CEREBRUM / "results" / {
        "grid": "grid", "check": "grid_check", "dry_run": "grid_dry_run",
    }[args.role]
    grid = None
    try:
        ledgers = sorted(root.glob("spend_*.jsonl"))
        done = cerebrum("statement", *(
            word for path in ledgers for word in ("--ledger", str(path))))
        if done.returncode:
            raise Stop(f"grid statement: {done.stderr[-500:]}", REFUSED)
        print(done.stdout, flush=True)
        if args.statement:
            return DONE
        check_role(args)
        if not re.fullmatch(r"[a-z0-9]{1,12}", args.prefix or ""):
            raise Stop("--prefix: 1 to 12 of a-z and 0-9, new for every "
                       "launch", REFUSED)
        if args.role == "grid" and args.only:
            raise Stop("--only is a check's or a dry run's: the grid runs "
                       "in its decided order", REFUSED)
        preflight()
        plan = load_plan(args.users)
        if args.only:
            names = {c["name"] for c in plan}
            unknown = set(args.only) - names
            if unknown:
                raise Stop(f"no such cell: {sorted(unknown)}", REFUSED)
            plan = [c for c in plan if c["name"] in args.only]
        if args.role == "check" and any(c["paid"] for c in plan):
            raise Stop("a check runs free cells only", REFUSED)
        if args.role == "dry_run":
            plan = dry(plan)
        host = (grid_host.DryHost if args.role == "dry_run"
                else grid_host.Host)()
        grid = Grid(root, args.role, args.prefix, plan, host,
                    approvals(os.environ.get("GRID_SPEND_APPROVED", "")),
                    users=args.users, rerun=args.rerun,
                    free_only=args.free_only)
        for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            signal.signal(sig, _interrupted)
        return grid.run()
    except Stop as e:
        say(f"STOP: {e}")
        return e.status
    except KeyboardInterrupt:
        say("STOP: interrupted")
        return STOPPED
    finally:
        if grid is not None:
            grid.processes.stop_all()
            if grid.saved:
                CONFIG.write_bytes(grid.saved)


def _interrupted(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    sys.exit(main())

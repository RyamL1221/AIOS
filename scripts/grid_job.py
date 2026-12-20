"""One cell of the full grid, as one self-contained job (NeurIPS Subtask
23a; docs/FULL_GRID.md, "On iLab").

    .venv/bin/python scripts/grid_job.py FOLDER

``FOLDER/job.json``, written by ``run_grid.py``, holds everything the job
needs: the cell, the code and the machine it must run on, what it may
spend. The job starts its own model server, database and kernel on free
ports, runs the harness, checks the result, and writes nowhere but in
``FOLDER`` (and, when the site names one, a scratch directory it empties).
It is the same program as a child process of the driver and as a Slurm
job.

It ends by writing one verdict, and a folder with none was interrupted:

- ``refused.json``: nothing was run (battery power, another GPU than the
  grid's, a full disk, changed code); the cell is as it was.
- ``cell.json``: complete. Written last, at once, after the results, the
  logs, the machine, the model server and the key search all passed.
- ``cell_failed.json``: it ran and does not count, with ``why``; ``stop``
  is true when the next cell would meet the same.

**It never judges**, and it calls Azure only for a cell whose job names a
ceiling, ``cap_usd``, which the driver sets from the user's yes. Only
then does it read the key file. A ``probe`` job runs no cell: it starts
every service, and writes down the host, the GPU, the model server's
version, the digests and how each model loads (``probe.json``).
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
import tarfile
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grid_host  # noqa: E402
import grid_services  # noqa: E402
from grid_services import AIOS, CEREBRUM  # noqa: E402

# What the cells run on; documents, tests and the analysis may change.
CODE = {
    "harness": (CEREBRUM, [
        "cerebrum", "benchmarks/shared_memory", "requirements-lock.txt",
        ":(exclude)benchmarks/shared_memory/grid.py",
        ":(exclude)benchmarks/shared_memory/grid_analysis.py",
        ":(exclude)benchmarks/shared_memory/grid_judge.py",
        ":(exclude)benchmarks/shared_memory/extractor_test.py",
        ":(exclude)benchmarks/shared_memory/lme_*",
        ":(exclude)benchmarks/shared_memory/*.md"]),
    # The example config is every cell's.
    "kernel": (AIOS, ["aios", "runtime", "scripts/set_memory_mode.py",
                      "requirements-lock.txt"]),
}
# The driver itself may be mended between two launches: what a cell is run
# with is in its job. Each cell records the commit of the driver its
# launch began with, and no job starts once these files differ from it.
DRIVER = {
    "harness": (CEREBRUM, ["benchmarks/shared_memory/grid.py"]),
    "kernel": (AIOS, ["scripts/run_grid.py", "scripts/grid_job.py",
                      "scripts/grid_host.py", "scripts/grid_services.py"]),
}
# Exit statuses.
DONE, REFUSED, FAILED, INTERRUPTED = 0, 1, 5, 7
# The harness's own.
HARNESS_CEILING, HARNESS_FAILED_TRIAL = 4, 5
WATCH_SECONDS = 5.0
# Looks in a row that could not read the machine before a cell ends.
UNREAD = 5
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
# The local server's errors are LiteLLM's too. A writer asks again after
# one; a trial it fails is a failed trial. They are counted, no more.
LOCAL_ERRORS = re.compile(r"Ollama|ollama|localhost:11434|127\.0\.0\.1:")
# A traceback's source line names an error, not whose it was.
SOURCE_LINE = re.compile(r"^\s*(raise|except|return)\b")
LOCAL_CALLS = re.compile(
    r"Starting processing for (\d+) tasks on model '([^']+)'")


class Refused(Exception):
    """Nothing was run."""


class Interrupted(BaseException):
    """A signal: the driver stopped, or Slurm's time limit is near."""


def say(text: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {text}", flush=True)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)


class GitFailed(Exception):
    """git gave no answer (exit 128 and the like): not a difference."""


def differs(repo: Path, *args: str) -> bool:
    """``git diff --quiet ARGS``: exit 1 is a difference, 0 none; any
    other exit is git failing, never read as either (Subtask 23c)."""
    done = git(repo, "diff", "--quiet", *args)
    if done.returncode not in (0, 1):
        raise GitFailed(f"git diff in {repo} failed (exit "
                        f"{done.returncode}): {done.stderr.strip()[-300:]}")
    return done.returncode == 1


def same_code(commits: Dict[str, str], where=None) -> List[str]:
    """The repositories whose working tree's code (``CODE``, or the files
    ``where`` names) differs from ``commits``. A recorded commit the
    clone does not hold raises ``GitFailed``: a folder begun before the
    history rewrite of 2026-12-16 records the old hashes."""
    changed = []
    for name, (repo, paths) in (where or CODE).items():
        commit = commits[name]
        if (git(repo, "rev-parse", "--git-dir").returncode == 0 and git(
                repo, "cat-file", "-e", f"{commit}^{{commit}}").returncode):
            raise GitFailed(
                f"{name}: the recorded commit {commit or '(none)'} is not "
                f"in this clone of {repo}: for example, a folder begun "
                "before the history rewrite of 2026-12-16 records the old "
                "hashes (docs/COMMIT_MAP.md maps them), and a shallow "
                "clone or an unpushed commit lacks one. Begin a fresh "
                "folder, or fetch the commit")
        if differs(repo, commit, "--", *paths):
            changed.append(name)
    return changed


def write_at_once(path: Path, record: Any) -> None:
    """A reader finds the whole file or none."""
    partial = path.with_suffix(".partial")
    partial.write_text(json.dumps(record, indent=1) + "\n")
    partial.replace(path)


def cerebrum(*args: str) -> subprocess.CompletedProcess:
    """Cerebrum's ``grid.py``: the cells, and what a finished one is."""
    return subprocess.run(
        [str(CEREBRUM / ".venv/bin/python"), "-m",
         "benchmarks.shared_memory.grid", *args], cwd=CEREBRUM,
        capture_output=True, text=True,
        env=grid_services.clean_env(AIOS_ROOT=str(AIOS)))


def log_problems(text: str, cell: dict, harness: str = ""
                 ) -> Dict[str, Any]:
    """What a cell's kernel log says against it: ``cell`` problems spoil
    the cell, ``run`` problems the next one too. Model calls are looked
    for in the harness's log as well: agents that keep their own memory
    extract there."""
    found: Dict[str, Any] = {"cell": [], "run": []}
    if cell["locus"] != "kernel":
        ops = len(MEMORY_OPS.findall(text))
        if ops:
            found["cell"].append(f"{ops} memory operations in a kernel with "
                                 "memory off")
    elif cell["block"] != "v1":
        turns = len(STORED_TURN.findall(text))
        if turns:
            found["cell"].append(f"{turns} chat turns stored by the kernel")
    errors = [line for line in (*text.splitlines(), *harness.splitlines())
              if PROVIDER_ERRORS.search(line)
              and not SOURCE_LINE.match(line)]
    refused = [line for line in errors if not LOCAL_ERRORS.search(line)]
    found["local_errors"] = len(errors) - len(refused)
    if refused:
        found["run"].append(f"{len(refused)} lines of refused or dropped "
                            f"model calls: {refused[0][:200]}")
    return found


def local_generations(text: str, local_models: List[str]) -> int:
    """The chat calls the kernel sent to the local server."""
    return sum(int(n) for n, name in LOCAL_CALLS.findall(text)
               if name in local_models)


def last_line(log: Path, start: str) -> Optional[str]:
    """The last line of ``log`` that begins with ``start``."""
    if not log.exists():
        return None
    lines = [line for line in log.read_text(errors="replace").splitlines()
             if line.startswith(start)]
    return lines[-1][:400] if lines else None


class Job:
    """One folder, from its ``job.json`` to its verdict."""

    def __init__(self, folder: Path, services=grid_services,
                 host=None):
        self.folder = Path(folder).resolve()
        self.job = json.loads((self.folder / "job.json").read_text())
        self.cell: dict = self.job["cell"]
        self.role, self.site = self.job["role"], self.job["site"]
        self.local = self.job["where"] == "local"
        self.dry = self.job["dry"]
        self.services = services
        self.processes = services.Processes(self.folder / "pids.json")
        self._host = host
        self.hardware: Dict[str, Any] = {}
        self.secrets: List[str] = []
        self.work = self.folder / "stores"
        self.spilled = False  # the key is in the stores
        self.in_flight = False  # a user's calls are being made

    def claim(self) -> bool:
        """A folder is one run's: a script submitted twice would run the
        cell beside itself, or pay for a finished one again."""
        try:
            os.close(os.open(self.folder / "claimed",
                             os.O_CREAT | os.O_EXCL, 0o600))
            return True
        except FileExistsError:
            return False

    # -- before anything is changed -----------------------------------------

    def check_code(self) -> None:
        if self.dry:
            return
        try:
            changed = same_code(self.job["commits"])
            driver = same_code(self.job["driver"], DRIVER)
        except GitFailed as e:
            raise Refused(str(e))
        if changed:
            raise Refused("the code the cells run on is not the grid's "
                          f"({', '.join(changed)}): its cells and new ones "
                          "are not comparable")
        if driver:
            raise Refused("the driver changed since this launch began: "
                          "launch again")

    def check_machine(self) -> None:
        """The machine is the grid's kind: the one its probe ran on."""
        self.hardware = self.services.hardware()
        wanted = self.job["expected"].get("kind")
        if wanted is not None and self.hardware["kind"] != wanted:
            raise Refused(f"this machine is {self.hardware['kind']}, the "
                          f"grid's is {wanted}")

    def key(self) -> Dict[str, str]:
        """The key, for a paid cell with a ceiling; nothing otherwise."""
        if self.dry or not self.cell.get("paid"):
            return {}
        if not self.job.get("cap_usd"):
            raise Refused("a paid cell without a ceiling: no yes was given")
        keys = self.services.read_keys(Path(self.site["env_file"]))
        self.secrets = self.services.secret_values(keys)
        return keys

    def ready(self, host) -> None:
        """Everything that must hold before the cell starts."""
        for _ in range(UNREAD):
            known, unread = host.look([])
            if known or not unread:
                break
            time.sleep(WATCH_SECONDS)
        found = known + unread or self.check_server(host)
        if found:
            raise Refused("; ".join(found))

    # -- the services -------------------------------------------------------

    def open_work(self) -> None:
        """Where the stores are while the cell runs: the folder, or a new
        directory on the site's scratch disk."""
        if self.site.get("scratch"):
            text = os.path.expanduser(os.path.expandvars(
                self.site["scratch"]))
            if "$" in text:
                raise Refused(f"scratch {text}: no such variable here")
            scratch = Path(text)
            if not scratch.is_absolute():
                raise Refused(f"scratch {text} is not a full path")
            scratch.mkdir(parents=True, exist_ok=True)
            self.work = Path(tempfile.mkdtemp(prefix="grid_", dir=scratch))
        else:
            self.work.mkdir()
        # A job killed without warning leaves them there.
        write_at_once(self.folder / "work.json", {
            "stores": str(self.work), "host": self.hardware.get("host")})

    def close_work(self) -> None:
        """Pack the stores into the folder; none is left elsewhere. Those
        with the key in them are not kept."""
        if not self.work.exists():
            return
        if self.spilled:
            shutil.rmtree(self.work)
            return
        # A key pair Ollama made for itself, and a cache: no record.
        shutil.rmtree(self.work / "ollama_home", ignore_errors=True)
        partial = self.folder / "stores.partial"
        with tarfile.open(partial, "w:gz", compresslevel=1) as tar:
            tar.add(self.work, "stores")
        partial.rename(self.folder / "stores.tar.gz")
        shutil.rmtree(self.work)

    def model_server(self) -> str:
        given = self.site["ollama"].get("url")
        return given or self.services.start_ollama(
            self.processes, self.folder, self.work,
            self.site["ollama"]["binary"], self.site["ollama"]["models"])

    def host(self, url: str):
        if self._host is not None:
            return self._host
        ollama = grid_host.Ollama(url, self.folder / "ollama.log",
                                  self.site["ollama"].get("models", ""))
        make = grid_host.DryHost if self.dry else grid_host.Host
        return make(ollama, self.local, [self.folder, self.work])

    def database(self) -> Dict[str, str]:
        """Neo4j, for the cells that use it."""
        if self.cell.get("backend") != "graphiti":
            return {}
        how = self.site["neo4j"]
        if how.get("given"):
            return {k: os.environ[k] for k in (
                "NEO4J_URI", "NEO4J_USER", "NEO4J_PASSWORD")}
        return self.services.start_neo4j(self.processes, self.folder,
                                         self.work, how)

    def check_server(self, host) -> List[str]:
        """The model server's version and digests are the grid's. The
        probe may have read more models than this cell's grid uses."""
        wanted = self.job["expected"].get("server")
        try:
            found = host.server(self.job["local_models"])
        except (OSError, ValueError, KeyError) as e:
            return [f"the model server does not answer ({e})"]
        missing = [m for m, digest in found["digests"].items()
                   if not digest]
        if missing and not self.dry:
            return [f"the model server lacks {missing}"]
        if wanted is not None:
            wanted = {"version": wanted["version"], "digests": {
                m: wanted["digests"].get(m) for m in found["digests"]}}
        return [] if wanted in (None, found) else [
            f"the model server is {found}, the grid's {wanted}"]

    def check_runners(self, runners: Dict[str, Any]) -> List[str]:
        """Batch and context are the probe's. (The load mode, which Ollama
        picks from the free memory, is recorded: it changes how the
        weights are read, not the arithmetic.)"""
        wanted = self.job["expected"].get("runners")
        if wanted is None or "not checked" in runners:
            return []
        keys = ("batch", "context")
        return [f"{model} loaded with {settings}, the grid's with "
                f"{wanted.get(model)}" for model, settings in runners.items()
                if {k: settings[k] for k in keys}
                != {k: wanted.get(model, {}).get(k) for k in keys}]

    # -- the cell -----------------------------------------------------------

    def harness_args(self) -> List[str]:
        args = list(self.cell["harness"])
        args += ["--run-id", self.job["run_id"],
                 "--output", str(self.folder),
                 "--backend-ledger", str(self.folder / "spend.jsonl"),
                 "--ledger-scope", "all",
                 "--ledger-estimate", str(self.cell["rate_usd"])]
        if self.job.get("cap_usd"):
            args += ["--backend-ceiling", str(self.job["cap_usd"])]
        for user in self.job["lost"]:
            args += ["--may-fail", str(user)]
        if any(a.startswith("--judge") for a in args) \
                or "--no-judge" not in args:
            raise Refused("a grid cell never judges")
        return args

    def watch(self, process, host) -> List[str]:
        """Wait for the harness; what went wrong under it ends it: at
        once when it is known, after ``UNREAD`` looks in a row when the
        machine does not answer."""
        in_a_row = 0
        while process.poll() is None:
            known, unread = host.look(self.cell["local_models"])
            in_a_row = in_a_row + 1 if unread else 0
            if known or in_a_row >= UNREAD:
                self.processes.stop(process)
                return known or unread
            time.sleep(WATCH_SECONDS)
        return []

    def check_results(self) -> List[str]:
        """``grid.problems`` of the cell's results file."""
        path = self.folder / f"results_{self.cell['method']}.json"
        if not path.exists():
            return ["no results file"]
        command = ["check", "--cell", self.cell["name"], "--results",
                   str(path), "--users", str(self.cell["users"])]
        for user in self.job["lost"]:
            command += ["--lost", str(user)]
        if self.dry:
            command += ["--model", DRY_MODELS[self.cell["model"]],
                        "--extractor", DRY_EXTRACTOR]
        done = cerebrum(*command)
        if done.returncode == 0:
            return []
        return (done.stdout.strip() or done.stderr.strip()[-500:]
                or "its check failed").splitlines()

    def check_keys(self) -> List[str]:
        """The key's value in anything the job wrote."""
        stores = self.services.find_keys(self.work, self.secrets)
        others = [f for f in self.services.find_keys(
            self.folder, self.secrets)
            if not (self.folder / f).is_relative_to(self.work)]
        self.spilled = bool(stores)
        found = []
        if others:
            found.append(f"the key is in {', '.join(others)}: redact it "
                         "before anything is copied")
        if stores:
            found.append(f"the key is in the stores ({', '.join(stores)}): "
                         "they are not kept")
        return found

    def book(self) -> None:
        """The user whose trial was stopped under way: their calls were
        made, and the harness writes a user's line when the trial ends.
        Booked at the expected rate, and so is a line cut short."""
        if not (self.in_flight and self.job.get("cap_usd")):
            return
        path = self.folder / "spend.jsonl"
        lines = path.read_text().splitlines() if path.exists() else []
        kept = [line for line in lines if _parses(line)]
        kept.append(json.dumps({
            "at": now(), "run_id": self.job["run_id"], "trial_index": None,
            "usd": self.cell["rate_usd"], "priced": False,
            "note": "under way when the job was stopped"}))
        # Never half of it: a full disk must not lose what was spent.
        partial = self.folder / "spend.partial"
        partial.write_text("\n".join(kept) + "\n")
        partial.replace(path)
        self.in_flight = False

    def run(self) -> int:
        """The verdict's exit status."""
        os.umask(0o077)
        self.folder.chmod(0o700)
        try:
            args = self.harness_args() if self.role != "probe" else []
            self.check_code()
            self.check_machine()
            keys = self.key()
            self.open_work()
            host = self.host(self.model_server())
            self.ready(host)
        except (Refused, self.services.ServiceError) as e:
            self.processes.stop_all()
            if self.work.exists():
                shutil.rmtree(self.work)
            say(f"REFUSED: {e}")
            write_at_once(self.folder / "refused.json", {"why": [str(e)]})
            return REFUSED
        if self.role == "probe":
            return self.probe(host)
        return self.run_cell(args, keys, host)

    def verdict(self, why: List[str], stop: bool, record: dict,
                ceiling: bool = False) -> int:
        """The last thing a cell's job does, once nothing it started runs
        any more; no signal cuts it short."""
        ignore_signals()
        self.book()
        leaked = self.check_keys()
        why, stop = why + leaked, stop or bool(leaked)
        record = {**record, "why": why, "ended_at": now()}
        if why:
            say(f"FAILED: {'; '.join(why)}")
            write_at_once(self.folder / "cell_failed.json", {
                **record, "stop": stop, "ceiling": ceiling})
            return FAILED
        results = self.folder / f"results_{self.cell['method']}.json"
        record["results"] = hashlib.sha256(results.read_bytes()).hexdigest()
        # Last: a cell is complete when this file is there.
        write_at_once(self.folder / "cell.json", record)
        say(f"done {self.cell['name']}")
        return DONE

    def interrupted(self, why: str) -> int:
        """Stopped from outside, or by an error of this program. No
        verdict: the cell is as if it had not run, but for what it spent
        and for a key it left somewhere."""
        ignore_signals()
        self.processes.stop_all()
        say(f"interrupted: {why}")
        self.book()
        leaked = self.check_keys()
        if leaked:
            write_at_once(self.folder / "cell_failed.json", {
                "why": leaked + [f"interrupted: {why}"], "stop": True,
                "ceiling": False, "ended_at": now()})
            return FAILED
        write_at_once(self.folder / "interrupted.json",
                      {"why": why, "at": now()})
        return INTERRUPTED

    def run_cell(self, args: List[str], keys: Dict[str, str], host) -> int:
        record = {
            "role": self.role, "name": self.cell["name"],
            "sha256": self.cell["sha256"], "users": self.cell["users"],
            "commits": self.job["commits"], "driver": self.job["driver"],
            "where": self.job["where"], "run_id": self.job["run_id"],
            "cap_usd": self.job.get("cap_usd"), "lost": self.job["lost"],
            "hardware": self.hardware, "started_at": now()}
        write_at_once(self.folder / "started.json", {
            "pid": os.getpid(), "host": self.hardware.get("host"),
            "at": record["started_at"]})
        say(f"start {self.cell['name']} ({self.cell['users']} users)")
        try:
            why, stop, status = self.attempt(args, keys, host, record)
        finally:
            self.processes.stop_all()
        if status is not None:
            why += self.check_results()
            if not self.dry:
                try:
                    if same_code(self.job["commits"]):
                        why.append("the code changed while it ran")
                except GitFailed as e:
                    why.append(f"the code could not be compared after "
                               f"the cell: {e}")
        return self.verdict(why, stop, record, status == HARNESS_CEILING)

    def attempt(self, args: List[str], keys: Dict[str, str], host,
                record: dict) -> Tuple[List[str], bool, Optional[int]]:
        """Start the kernel and the harness and watch them: what speaks
        against the cell, whether it would against the next one too, and
        the harness's status (None when it did not start)."""
        watch = host.machine.Watch()
        kernel_log = self.folder / "kernel.log"
        harness_log = self.folder / "cell.log"
        try:
            runners = host.prepare(self.cell["local_models"])
        except (OSError, ValueError, KeyError, RuntimeError) as e:
            return ([f"the model server did not load the cell's models: "
                     f"{e}"], True, None)
        record["runners"] = runners
        wrong = self.check_runners(runners)
        if wrong:
            return wrong, True, None
        mark = host.ollama.mark()
        try:
            # Last, so that the job's database is never the key file's.
            env = self.services.local_env(self.work,
                                          **{**keys, **self.database()})
            url = self.services.start_kernel(
                self.processes, self.folder, self.work,
                self.services.kernel_config(
                    self.work, self.cell["mode"], self.job["models"],
                    host.ollama.url), env)
        except self.services.ServiceError as e:
            return [str(e)], True, None
        self.in_flight = True
        harness = self.processes.start(
            [CEREBRUM / ".venv/bin/python", "-m",
             "benchmarks.shared_memory.run_evaluation", *args],
            CEREBRUM, harness_log, {
                **env, "AIOS_ROOT": str(AIOS), "CEREBRUM_KERNEL_URL": url,
                "CEREBRUM_NATIVE_MEMORY_DIR": str(self.work / "native"),
                "CEREBRUM_REPLICATED_MEMORY_DIR": str(self.work
                                                      / "replicated")})
        spoiled = self.watch(harness, host)
        self.in_flight = bool(spoiled)
        status = harness.returncode
        over = watch.stop()
        text = kernel_log.read_text(errors="replace")
        logged = log_problems(text, self.cell, harness_log.read_text(
            errors="replace"))
        server = host.after(
            mark, self.cell["local_models"],
            local_generations(text, self.cell["local_models"]), runners)
        server["problems"] += self.check_server(host)
        server["is"] = self.job["expected"].get("server")
        record.update(machine=over, server=server,
                      free_gb=round(host.free_gb(), 1),
                      local_errors=logged["local_errors"])
        why = spoiled + logged["run"] + logged["cell"] + server["problems"]
        if over.get("slept_seconds"):
            why.append(f"the machine slept {over['slept_seconds']} s")
        if status == HARNESS_CEILING:
            why.append("stopped at the ceiling")
        elif status == HARNESS_FAILED_TRIAL:
            why.append(last_line(harness_log, "STOPPED AT A FAILED TRIAL")
                       or "stopped at a failed trial")
        elif status and not spoiled:
            why.append(f"the harness ended with status {status}")
        return (why, bool(spoiled or logged["run"] or server["problems"]),
                status)

    # -- the probe ----------------------------------------------------------

    def probe(self, host) -> int:
        """Start everything a cell needs and write down what it ran on.
        No cell, no key, no chat but the models' loading."""
        found: Dict[str, Any] = {"hardware": self.hardware, "at": now(),
                                 "free_gb": round(host.free_gb(), 1)}
        try:
            found["server"] = host.server(self.job["local_models"])
            found["runners"] = {}
            for name in self.job["local_models"]:
                found["runners"].update(host.prepare([name]))
            env = self.services.local_env(self.work, **self.database())
            url = self.services.start_kernel(
                self.processes, self.folder, self.work,
                self.services.kernel_config(
                    self.work, self.cell["mode"], self.job["models"],
                    host.ollama.url), env)
            found["kernel"] = self.services.answers(url + "/memory/config")
        except (OSError, ValueError, KeyError, RuntimeError,
                self.services.ServiceError) as e:
            say(f"the probe failed: {e}")
            write_at_once(self.folder / "cell_failed.json",
                          {**found, "why": [str(e)], "stop": True,
                           "ended_at": now()})
            return FAILED
        finally:
            self.processes.stop_all()
        write_at_once(self.folder / "probe.json", found)
        say(f"probe: {json.dumps(found['hardware']['kind'])}, Ollama "
            f"{found['server']['version']}")
        return DONE


def _parses(line: str) -> bool:
    try:
        json.loads(line)
        return True
    except ValueError:
        return False


def ignore_signals() -> None:
    """From here on the job only tidies up. Slurm signals again when the
    time limit is reached."""
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, signal.SIG_IGN)


def _interrupted(signum, frame):
    raise Interrupted(signal.Signals(signum).name)


def main(argv=None) -> int:
    os.environ.update(grid_services.direct(os.environ))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("folder", type=Path)
    args = parser.parse_args(argv)
    job = Job(args.folder)
    if not job.claim():
        say(f"REFUSED: {job.folder} has run, or runs now. Nothing was "
            "touched")
        return REFUSED
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, _interrupted)
    try:
        return job.run()
    except Interrupted as e:
        return job.interrupted(str(e))
    except Exception as e:
        traceback.print_exc()
        return job.interrupted(f"{type(e).__name__}: {e}")
    finally:
        ignore_signals()
        job.processes.stop_all()
        job.close_work()


if __name__ == "__main__":
    sys.exit(main())

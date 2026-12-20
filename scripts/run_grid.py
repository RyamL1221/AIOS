"""The full grid's driver (NeurIPS Subtask 23a; docs/FULL_GRID.md, "Build
order" and "On iLab"): option (c)'s cells in the decided order.

    .venv/bin/python scripts/run_grid.py --role grid --prefix g1
    .venv/bin/python scripts/run_grid.py --role grid --statement

The cells, their commands, what they are expected to cost and what counts
as finished are Cerebrum's ``benchmarks/shared_memory/grid.py``. A cell
is one job, ``grid_job.py``, with a folder of its own: it starts what it
needs, checks itself and writes its verdict. This file writes the jobs,
decides which runs next and when to stop.

**Where.** ``--where local`` (the laptop) runs the jobs one at a time as
child processes. ``--where slurm --site FILE`` submits the same jobs with
``sbatch``, as many at once as the site file allows, and returns: run it
again to take in what has finished and submit the next (``--follow`` does
so every minute). ``--no-submit`` writes the job scripts and prints the
commands instead. The site file (``scripts/grid_site.example.json``)
names the partition, the GPU, the paths and the key file's path, never a
key.

**It never judges.** Every cell runs ``--no-judge``; the judge window is
``grid_judge.py``, after the last cell, with an approval of its own.

**It never spends without a yes.** It prints the cost and time statement,
then stops (exit 3) at the first cell that calls Azure unless
``GRID_SPEND_APPROVED`` names its stage and a ceiling in dollars, as in
``core:320`` (several: ``v1:300,core:320``). A paid cell gets a ceiling of
its own, twice what it is expected to cost, and starts only when what its
stage has spent, what its running cells may still spend and what this one
is expected to cost fit under the user's. ``--free-only`` passes over the
paid.

**Roles.** ``grid`` needs the pre-registration: both repositories' code
at the tag ``TAG``. ``check`` runs named free cells on any commit, in a
folder of its own. ``dry_run`` runs on CI's stub server only, with the
network guard loaded and a stub in place of every paid model. A folder
belongs to the role, the code, the plan and the machine it was started
with: its first act is a probe job, which reads the GPU, the model
server's version, the digests and the load settings every cell must then
meet. ``--probe`` runs that job alone.

**A finished cell is not run again**, and only a finished cell is
skipped: one with ``cell.json``, whose results are the bytes that passed.
A cell that fails any check is moved to ``set_aside`` with its reasons
and runs again only on ``--rerun NAME``. One that was interrupted runs
again by itself, once. Two set aside in a row stop the run, and so does
anything that would spoil the next cell too. A user who failed, and would
again, can be given up for a cell on the user's word (``--accept-lost
CELL:USER``): the analysis then leaves that user out of every comparison
with that cell, and says so.

On the laptop run it detached, on power, the lid open:

    nohup caffeinate -dims .venv/bin/python scripts/run_grid.py \\
        --role grid --prefix g1 >> ../Cerebrum/results/grid/driver.log 2>&1 &
"""
import argparse
import fcntl
import hashlib
import json
import math
import os
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Set

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grid_job  # noqa: E402
from grid_job import (  # noqa: E402
    AIOS, CEREBRUM, CODE, DRIVER, DRY_EXTRACTOR, DRY_MODELS, GitFailed,
    cerebrum, differs, git, same_code, say, write_at_once,
)
from grid_services import NEO4J_IMAGE, answers, direct  # noqa: E402

JOB = AIOS / "scripts" / "grid_job.py"
PYTHON = AIOS / ".venv" / "bin" / "python"
TAG = "neurips-grid-prereg"
# Exit statuses. UNFINISHED: jobs are queued or running.
DONE, REFUSED, NOT_APPROVED, CEILING, STOPPED, UNFINISHED = 0, 1, 3, 4, 7, 8
IN_A_ROW = 2
# A paid cell may spend this many times what it is expected to: the rate
# of a cell never measured is an estimate.
CELL_CEILING = 2.0
# The same for a Slurm job's time, with half an hour for its start.
CELL_HOURS, START_HOURS = 2.0, 0.5
FOLLOW_SECONDS = 60.0
# Inside an allocation: how often the driver looks at its jobs, and at the
# disk while they write.
WAIT_SECONDS = 5.0
QUOTA_SECONDS = 60.0
# A job past its time is asked to stop, then killed this long after.
KILL_SECONDS = 300.0
# A cell's folder before any has finished (bytes); the site may say.
CELL_BYTES_GUESS = 1_000_000_000

LOCAL_SITE = {
    "ollama": {"binary": "ollama", "models": "~/.ollama/models"},
    "neo4j": {"docker": NEO4J_IMAGE},
    "env_file": str(AIOS / ".env"), "scratch": None}
# A dry run's model server is the stub, its database the container's.
DRY_SITE = {**LOCAL_SITE, "ollama": {"url": "http://localhost:11434"},
            "neo4j": {"given": True}}
SLURM_KEYS = {"partition": str, "account": str, "gres": str, "cpus": int,
              "mem_gb": int, "max_hours": (int, float, type(None)),
              "max_jobs": int, "max_paid_jobs": int, "extra": list,
              "gpus": int, "gpu_type": str}
SITE_KEYS = {"ollama": dict, "neo4j": dict, "env_file": str,
             "scratch": (str, type(None)), "slurm": dict, "quota": list,
             "cell_bytes_guess": int, "time_factor": (int, float)}


class Stop(Exception):
    """End the run now: ``status`` and why. With ``drain``, inside an
    allocation, the cells already running finish first: nothing about
    them is known to be wrong."""

    def __init__(self, why: str, status: int = STOPPED,
                 drain: bool = False):
        super().__init__(why)
        self.status, self.drain = status, drain


_SHA: Dict[tuple, str] = {}


def sha256(path: Path) -> str:
    """Hashed once while the file is unchanged: an allocation looks at
    every finished cell every few seconds."""
    seen = path.stat()
    key = (str(path), seen.st_size, seen.st_mtime_ns)
    if key not in _SHA:
        _SHA[key] = hashlib.sha256(path.read_bytes()).hexdigest()
    return _SHA[key]


def approvals(text: str) -> Dict[str, float]:
    """``GRID_SPEND_APPROVED``: ``stage:dollars``, comma-separated."""
    found = {}
    for part in filter(None, (p.strip() for p in text.split(","))):
        stage, _, usd = part.partition(":")
        if stage not in ("v1", "core", "rest") or not re.fullmatch(
                r"[0-9]+(\.[0-9]+)?", usd) or float(usd) <= 0:
            raise Stop(f"GRID_SPEND_APPROVED: {part!r} is not STAGE:DOLLARS "
                       "with a stage of v1, core or rest", REFUSED)
        found[stage] = float(usd)
    return found


def load_site(path: Path, check_paths: bool = False) -> dict:
    """A site file, with no key this driver does not know: a misspelled
    one would be a limit not applied."""
    site = json.loads(Path(path).read_text())
    site.pop("_", None)  # the example's remark
    for found, known, where in ((site, SITE_KEYS, ""),
                                (site.get("slurm") or {}, SLURM_KEYS,
                                 "slurm.")):
        for key, value in found.items():
            if key not in known:
                raise Stop(f"{path}: unknown key {where}{key}", REFUSED)
            if not isinstance(value, known[key]) or isinstance(value, bool):
                raise Stop(f"{path}: {where}{key} is {value!r}", REFUSED)
    missing = [k for k in ("ollama", "neo4j", "env_file", "slurm")
               if k not in site]
    missing += [f"slurm.{k}" for k in ("gres", "max_hours", "max_jobs",
                                       "max_paid_jobs")
                if k not in site.get("slurm", {})]
    if missing:
        raise Stop(f"{path}: missing {', '.join(missing)}", REFUSED)
    if not all(re.fullmatch(r"[\x21-\x7e]+", str(x))
               for x in site["slurm"].get("extra", ())):
        raise Stop(f"{path}: slurm.extra holds one option each", REFUSED)
    if site.get("time_factor", 1.0) < 1:
        raise Stop(f"{path}: time_factor is how many times the laptop's "
                   "hours a cell may take, 1 or more", REFUSED)
    slurm = site["slurm"]
    if "gpus" in slurm and not 1 <= slurm["gpus"] <= 8:
        raise Stop(f"{path}: slurm.gpus is 1 to 8, one node's", REFUSED)
    if "gpu_type" in slurm and not re.fullmatch(r"[A-Za-z0-9_]+",
                                                 slurm["gpu_type"]):
        raise Stop(f"{path}: slurm.gpu_type is a gres type, as a4500",
                   REFUSED)
    for entry in site.get("quota", ()):
        if not (isinstance(entry, dict) and set(entry) == {
                "path", "budget_bytes"} and isinstance(entry["path"], str)
                and os.path.isabs(os.path.expanduser(entry["path"]))
                and isinstance(entry["budget_bytes"], int)
                and not isinstance(entry["budget_bytes"], bool)
                and entry["budget_bytes"] > 0):
            raise Stop(f"{path}: each quota is a full path and a "
                       f"budget_bytes above 0, not {entry!r}", REFUSED)
        # A path not there measures nothing, and would stop nothing.
        if check_paths and not Path(os.path.expanduser(
                entry["path"])).is_dir():
            raise Stop(f"{path}: the quota path {entry['path']} is not "
                       "there", REFUSED)
    return site


# -- where a job runs ---------------------------------------------------------

class Local:
    """The jobs as child processes, one at a time."""

    name, parallel, paid_parallel = "local", 1, 1
    # Held, not listened on: one launch at a time on this machine,
    # whatever its folder, with no file left behind.
    CLAIM = 47655

    def __init__(self):
        self.process: Optional[subprocess.Popen] = None
        self.claimed = socket.socket()

    def claim(self) -> None:
        if answers("http://localhost:8000/status"):
            raise Stop("a kernel answers on port 8000: another run uses "
                       "this machine", REFUSED)
        try:
            self.claimed.bind(("127.0.0.1", self.CLAIM))
        except OSError:
            raise Stop("another launch holds this machine", REFUSED)

    def start(self, folder: Path, cell: dict) -> None:
        with open(folder / "job.out", "w") as handle:
            self.process = subprocess.Popen(
                [str(PYTHON), str(JOB), str(folder)], cwd=AIOS,
                stdout=handle, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True)
        write_at_once(folder / "submitted.json", {"pid": self.process.pid})
        self.process.wait()
        self.process = None
        reap(folder)

    def running(self, folders: List[Path]) -> Set[Path]:
        """Those of ``folders`` whose job, or something it started, still
        runs: an earlier launch was killed."""
        return {f for f in folders if any(map(_is_ours, _pids(f)))}

    def stop(self) -> None:
        """End the job in order: it stops what it started and packs up."""
        if self.process is None:
            return
        self.process.send_signal(signal.SIGTERM)
        try:
            self.process.wait(180)
        except subprocess.TimeoutExpired:
            self.process.kill()


def _pids(folder: Path) -> List[int]:
    found = []
    for name in ("submitted.json", "pids.json"):
        path = folder / name
        if path.exists():
            value = json.loads(path.read_text())
            found += value if isinstance(value, list) else [
                value[k] for k in ("pid",) if k in value]
    return found


def _is_ours(pid: int) -> bool:
    """Whether ``pid`` is a job or a process of one, still running. A
    number is reused after a restart, so the command is read too."""
    command = subprocess.run(["ps", "-o", "command=", "-p", str(pid)],
                             capture_output=True, text=True).stdout
    return any(name in command for name in (
        "grid_job", "runtime.launch", "run_evaluation", "ollama serve",
        "grid-neo4j"))


class Slurm:
    """The jobs through ``sbatch``."""

    name = "slurm"

    def __init__(self, site: dict, submit: bool = True):
        self.options, self.submit = site["slurm"], submit
        self.parallel = self.options["max_jobs"]
        self.paid_parallel = self.options["max_paid_jobs"]

    @staticmethod
    def environment() -> Dict[str, str]:
        """Without Slurm's own variables: they override the script's
        lines (its name, ``--export=NONE``, ``--no-requeue``)."""
        return {k: v for k, v in os.environ.items()
                if k == "SLURM_CONF" or not k.startswith(
                    ("SBATCH_", "SQUEUE_", "SLURM_"))}

    def script(self, folder: Path, cell: dict) -> Path:
        """The job script: no key and no variable of this shell in it."""
        o = self.options
        hours = (cell["users"] * cell["seconds"] / 3600 * CELL_HOURS
                 + START_HOURS)
        if o.get("max_hours") and hours > o["max_hours"]:
            raise Stop(f"{cell['name']} asks for {hours:.1f} h, the site "
                       f"allows {o['max_hours']}", REFUSED)
        if re.search(r"[\s%\\]", str(folder)):
            raise Stop(f"{folder}: sbatch cannot name this output path",
                       REFUSED)
        minutes = math.ceil(hours * 60)
        lines = [f"--job-name=grid-{cell['name']}",
                 f"--output={folder}/job.out", "--open-mode=append",
                 "--export=NONE",
                 "--no-requeue", "--nodes=1", "--ntasks=1",
                 f"--gres={o['gres']}",
                 # Three minutes to stop and pack up before the limit.
                 *([f"--time={minutes // 60}:{minutes % 60:02d}:00",
                    "--signal=B:TERM@180"] if o.get("max_hours") else []),
                 *(f"--{flag}={o[key]}" for key, flag in (
                     ("partition", "partition"), ("account", "account"),
                     ("cpus", "cpus-per-task")) if key in o),
                 *([f"--mem={o['mem_gb']}G"] if "mem_gb" in o else []),
                 *o.get("extra", ())]
        path = folder / "job.sh"
        path.write_text(
            "#!/bin/bash\n" + "".join(f"#SBATCH {x}\n" for x in lines)
            + "umask 077\nexport HOME=\"${HOME:-$(getent passwd \"$(id -u)\""
            " | cut -d: -f6)}\"\n"
            f"cd {shlex.quote(str(AIOS))} || exit 1\n"
            f"exec {shlex.quote(str(PYTHON))} {shlex.quote(str(JOB))} "
            f"{shlex.quote(str(folder))}\n")
        return path

    def start(self, folder: Path, cell: dict) -> None:
        path = self.script(folder, cell)
        if not self.submit:
            say(f"not submitted: sbatch {path}")
            return
        done = subprocess.run(["sbatch", "--parsable", str(path)],
                              capture_output=True, text=True,
                              env=self.environment())
        job = job_id(done)
        write_at_once(folder / "submitted.json", {"slurm": job})
        say(f"submitted {cell['name']} as job {job}")

    def running(self, folders: List[Path]) -> Set[Path]:
        """Those still queued or running, by the job's name: one written
        with ``--no-submit`` is submitted by hand. Only a queue that
        answered says that a job has left it."""
        here = [f for f in folders if (f / "job.sh").exists()]
        if not here:
            return set()
        done = subprocess.run(
            ["squeue", "--noheader", "--me", "--format=%j"],
            capture_output=True, text=True, env=self.environment())
        if done.returncode:
            raise Stop(f"squeue: {done.stderr.strip()[-500:]}")
        queued = done.stdout.split()
        return {f for f in here if f"grid-{f.name}" in queued}

    def stop(self) -> None:
        """Submitted jobs go on without the driver."""


def reap(folder: Path) -> None:
    """What a job that was killed outright left: it stopped nothing, and
    what it started has sessions of its own; a harness would go on
    spending."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        left = [p for p in _pids(folder) if _is_ours(p)]
        for pid in left:
            try:
                os.killpg(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass  # it ended meanwhile
        for _ in range(100):
            if not any(map(_is_ours, left)):
                break
            time.sleep(0.1)


class Allocation:
    """Inside one Slurm allocation: up to one job per GPU at once, each a
    child process pinned to its GPU by ``CUDA_VISIBLE_DEVICES``."""

    name = "allocation"

    def __init__(self, site: dict, gpus: List[str], allocation: str):
        self.gpus, self.allocation = list(gpus), allocation
        # How much slower than the laptop's hours a cell may take here.
        self.time_factor = site.get("time_factor", 1.0)
        self.parallel = len(self.gpus)
        self.paid_parallel = min(site.get("slurm", {}).get(
            "max_paid_jobs", self.parallel), self.parallel)
        self.children: Dict[Path, tuple] = {}
        self.ended: Dict[Path, float] = {}
        # Nobody is there: a cell past twice its expected hours is
        # stopped, as a time limit would.
        self.deadline: Dict[Path, float] = {}
        self.killing: Set[Path] = set()

    def gpu_of(self, folder: Path) -> Optional[str]:
        return self.children[folder][1] if folder in self.children else None

    def start(self, folder: Path, cell: dict) -> None:
        # A folder run again is a new job: the old one's end is not its.
        self.ended.pop(folder, None)
        self.killing.discard(folder)
        busy = {gpu for f, (p, gpu) in self.children.items()
                if f not in self.ended and p.poll() is None}
        free = [g for g in self.gpus if g not in busy]
        if not free:
            raise Stop("no free GPU in the allocation: the driver counted "
                       "its jobs wrong")
        gpu = free[0]
        with open(folder / "job.out", "w") as handle:
            process = subprocess.Popen(
                [str(PYTHON), str(JOB), str(folder)], cwd=AIOS,
                stdout=handle, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True,
                env={**os.environ, "CUDA_VISIBLE_DEVICES": gpu})
        self.children[folder] = (process, gpu)
        self.deadline[folder] = time.time() + 3600 * self.time_factor * (
            cell["users"] * cell["seconds"] / 3600 * CELL_HOURS
            + START_HOURS)
        write_at_once(folder / "submitted.json", {
            "pid": process.pid, "gpu": gpu, "allocation": self.allocation})

    def _poll(self) -> None:
        for folder, (process, _) in self.children.items():
            if folder in self.ended:
                continue
            if process.poll() is not None:
                self.ended[folder] = time.time()
                reap(folder)
            elif time.time() > self.deadline.get(folder, math.inf):
                if folder in self.killing:
                    say(f"{folder.name} did not stop: killed")
                    process.kill()
                    self.deadline[folder] = math.inf
                else:
                    say(f"{folder.name} ran past its time: stopped")
                    process.send_signal(signal.SIGTERM)
                    self.killing.add(folder)
                    self.deadline[folder] = time.time() + KILL_SECONDS

    def running(self, folders: List[Path]) -> Set[Path]:
        self._poll()
        return {f for f in folders if f in self.children
                and f not in self.ended}

    def wait(self, seconds: float) -> None:
        """Until a job ends, or ``seconds``."""
        before, deadline = len(self.ended), time.monotonic() + seconds
        while time.monotonic() < deadline:
            self._poll()
            if len(self.ended) > before:
                return
            time.sleep(min(0.05, seconds))

    def join(self, folder: Path) -> None:
        while folder in self.children and folder not in self.ended:
            self.wait(1.0)

    def drain(self, look=None) -> None:
        """Let every running job end by itself; ``look()`` now and then
        (the quota), which may end them all."""
        while any(f not in self.ended for f in self.children):
            self.wait(WAIT_SECONDS)
            if look is not None:
                look()

    def stop(self) -> None:
        """End every job in order: each stops what it started and packs
        up."""
        self._poll()
        alive = [p for f, (p, _) in self.children.items()
                 if f not in self.ended]
        for process in alive:
            process.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 150
        for process in alive:
            try:
                process.wait(max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                process.kill()
        self._poll()


def allocation_gpus(rows=None, raw=None) -> List[str]:
    """The allocation's GPUs, one entry each for ``CUDA_VISIBLE_DEVICES``:
    Slurm's numbers, or nvidia-smi's ids of the same GPUs. A job that
    cannot tell which GPUs are its own runs none."""
    from grid_services import gpus as listed

    raw = raw or (lambda: listed(every=True))
    given = os.environ.get("CUDA_VISIBLE_DEVICES")
    if not given:
        raise Stop("no GPU in this allocation (CUDA_VISIBLE_DEVICES is "
                   "not set)", REFUSED)
    entries = [g.strip() for g in given.split(",") if g.strip()]
    found = (rows or listed)()
    if not found and not raw():
        return entries  # no nvidia-smi: a dry run
    if len(found) != len(entries):
        raise Stop(f"cannot tell the allocation's GPUs: Slurm gives "
                   f"{given}, nvidia-smi lists {len(found)}", REFUSED)
    return [row["uuid"] for row in found]


def allocation_script(root: Path, site_path: Path, site: dict,
                      argv: List[str]) -> Path:
    """One job for a whole stage: N GPUs of one kind on one node, the
    driver itself inside. No key and no variable of this shell in it."""
    o = site["slurm"]
    if "gpus" not in o or "gpu_type" not in o:
        raise Stop("an allocation needs slurm.gpus and slurm.gpu_type in "
                   "the site file", REFUSED)
    if re.search(r"[\s%\\]", str(root)):
        raise Stop(f"{root}: sbatch cannot name this output path", REFUSED)
    folder = root / "allocations"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"--job-name={allocation_name(root)}",
             f"--output={folder}/slurm-%j.out", "--export=NONE",
             "--no-requeue", "--nodes=1", "--ntasks=1",
             f"--gres=gpu:{o['gpu_type']}:{o['gpus']}",
             *(f"--{flag}={o[key]}" for key, flag in (
                 ("partition", "partition"), ("account", "account"),
                 ("cpus", "cpus-per-task")) if key in o),
             *([f"--mem={o['mem_gb']}G"] if "mem_gb" in o else [])]
    if o.get("max_hours"):
        minutes = math.ceil(o["max_hours"] * 60)
        lines += [f"--time={minutes // 60}:{minutes % 60:02d}:00",
                  "--signal=B:TERM@180"]
    lines += list(o.get("extra", ()))
    command = [str(PYTHON), str(AIOS / "scripts" / "run_grid.py"),
               "--where", "allocation", "--site", str(site_path),
               "--root", str(root), *argv]
    path = folder / f"job-{datetime.now():%Y%m%dT%H%M%S}.sh"
    path.write_text(
        "#!/bin/bash\n" + "".join(f"#SBATCH {x}\n" for x in lines)
        + "umask 077\nexport HOME=\"${HOME:-$(getent passwd \"$(id -u)\""
        " | cut -d: -f6)}\"\n"
        f"cd {shlex.quote(str(AIOS))} || exit 1\n"
        f"exec {' '.join(map(shlex.quote, command))}\n")
    return path


def job_id(done: subprocess.CompletedProcess) -> str:
    """The job id ``sbatch --parsable`` printed (``N`` or ``N;cluster``,
    alone on its line). A submission is made only when one was read: a
    site's wrapper may exit 0 when it rejects a job (iLab's does,
    Subtask 23c), so the exit status alone says nothing."""
    if done.returncode:
        raise Stop(f"sbatch: {done.stderr.strip()[-500:]}")
    found = [m.group(1) for m in (
        re.fullmatch(r"([0-9]+)(;\S+)?", line.strip())
        for line in done.stdout.splitlines()) if m]
    if len(found) != 1:
        said = "; ".join(x for x in (done.stdout.strip()[-500:],
                                     done.stderr.strip()[-500:]) if x)
        raise Stop("sbatch exited 0 but no job id could be read from what "
                   "it printed, so the driver records no submission: check "
                   "`squeue --me` before submitting again. It printed: "
                   f"{said or '(it printed nothing)'}")
    return found[0]


def allocation_name(root: Path) -> str:
    return "grid-" + hashlib.sha256(str(root).encode()).hexdigest()[:8]


def used_bytes(paths, under: Path) -> int:
    """What the files under ``paths`` take on the filesystem of ``under``
    (blocks, as a quota counts them); a path elsewhere counts nothing."""
    under, total = Path(under).expanduser().resolve(), 0
    for path in paths:
        if path is None or not Path(path).exists():
            continue
        path = Path(path).resolve()
        if path != under and under not in path.parents:
            continue
        for folder, _, files in os.walk(path):
            for name in files:
                try:
                    total += os.lstat(os.path.join(folder, name)).st_blocks \
                        * 512
                except OSError:
                    pass  # gone meanwhile
    return total


# -- one launch ---------------------------------------------------------------

class Grid:
    """One launch of the driver over one folder."""

    def __init__(self, root: Path, role: str, prefix: str, plan: List[dict],
                 approved: Dict[str, float], site: dict, launcher,
                 users: Optional[int] = None,
                 rerun: Optional[List[str]] = None, free_only: bool = False,
                 lost: Optional[List[str]] = None,
                 driver: Optional[Dict[str, str]] = None,
                 stage: Optional[str] = None,
                 only: Optional[List[str]] = None,
                 secrets: Optional[List[str]] = None):
        self.root, self.role, self.prefix = Path(root), role, prefix
        self.plan, self.approved, self.site = plan, approved, site
        self.launcher = launcher
        self.users, self.rerun = users, set(rerun or ())
        self.free_only = free_only
        self.new_lost = list(lost or ())
        # Every model the grid's cells load, and every one they chat with.
        self.local_models = sorted({m for c in plan
                                    for m in c["local_models"]})
        self.models = sorted({c["harness"][c["harness"].index(
            "--assistant-model") + 1] for c in plan})
        # The code this launch began with, whatever is committed later.
        self.driver = driver or self.commits(DRIVER)
        self.frozen: Dict[str, Any] = {}
        # What this launch runs: one stage of the plan, or some cells.
        self.todo = [c for c in plan if (stage is None or c["stage"] == stage)
                     and (only is None or c["name"] in only)]
        self.allocation = getattr(launcher, "allocation", None)
        # The key's values, to look for in what Slurm writes.
        self.secrets = list(secrets or ())

    @staticmethod
    def commits(where) -> Dict[str, str]:
        """Each repository's HEAD; one git cannot read is refused, never
        recorded as an empty commit (Subtask 23c)."""
        found = {}
        for name, (repo, _) in where.items():
            done = git(repo, "rev-parse", "HEAD")
            commit = done.stdout.strip()
            if done.returncode or not commit:
                raise Stop(f"cannot read {name}'s commit in {repo}: "
                           f"{done.stderr.strip()[-300:]}", REFUSED)
            found[name] = commit
        return found

    # -- what a folder is bound to ------------------------------------------

    def freeze(self) -> None:
        """Bind the folder to its role, code, plan and machine at its
        first launch, and refuse a later one that differs."""
        path = self.root / "grid.json"
        now = {"role": self.role, "users": self.users,
               "where": self.launcher.name,
               "plan": {c["name"]: c["sha256"] for c in self.plan}}
        if not path.exists():
            write_at_once(path, {
                **now, "commits": self.commits(CODE),
                "expected": expectation(self.probe())})
        self.frozen = json.loads(path.read_text())
        if self.allocation:
            # Every allocation probes first; its cells must meet the
            # grid's machine.
            found = expectation(self.probe())
            wanted = self.frozen["expected"]
            for key in ("kind", "server"):
                if found[key] != wanted[key]:
                    raise Stop(f"this allocation's {key} is {found[key]}, "
                               f"the grid's {wanted[key]}", REFUSED)
            for model, settings in found["runners"].items():
                if not isinstance(settings, dict):
                    continue  # a dry run's: not checked
                keys = ("batch", "context")
                if {k: settings.get(k) for k in keys} != {
                        k: wanted["runners"].get(model, {}).get(k)
                        for k in keys}:
                    raise Stop(f"this allocation loads {model} with "
                               f"{settings}, the grid with "
                               f"{wanted['runners'].get(model)}", REFUSED)
        for key, value in now.items():
            if self.frozen[key] != value:
                raise Stop(f"{path}: this folder was started with another "
                           f"{key}: its cells and new ones are not one grid",
                           REFUSED)
        self.check_code()

    def check_code(self) -> None:
        if self.role == "dry_run":
            return
        try:
            changed = same_code(self.frozen["commits"])
            driver = same_code(self.driver, DRIVER)
        except GitFailed as e:
            raise Stop(str(e), REFUSED)
        if changed:
            raise Stop("the code the cells run on changed since the first "
                       f"cell ({', '.join(changed)}): its cells and new "
                       "ones are not comparable", REFUSED)
        if driver:
            raise Stop("the driver changed since this launch began: launch "
                       "again", REFUSED)

    def probe(self, graph: bool = False) -> dict:
        """What the folder's machine is, from a job of its own; with
        ``graph`` it starts a database too, as when a cell needs one."""
        folder = (self.root / "allocations" / self.allocation / "probe"
                  if self.allocation else self.root / "probe")
        record = folder / "probe.json"
        if folder in self.launcher.running([folder]):
            raise Stop("the probe is queued or running: launch again when "
                       "it has ended", UNFINISHED)
        if not record.exists():
            if folder.exists():
                self.ended_badly(folder)
                if never_started(folder):
                    shutil.rmtree(folder)
                else:
                    self.move_away(folder, "probe", ["no verdict"])
                    raise Stop("the probe left no verdict (a time limit, a "
                               "lost node, an error): see its job.out "
                               "under set_aside, then launch again")
            graph = graph or any(c["backend"] == "graphiti"
                                 for c in self.plan)
            cell = {"name": "probe", "paid": False, "users": 1,
                    "seconds": 600.0, "local_models": self.local_models,
                    "backend": "graphiti" if graph else "inhouse",
                    "mode": self.plan[0]["mode"]}
            self.launch(folder, cell, role="probe", expected={},
                        commits=self.commits(CODE))
            if self.allocation:
                self.launcher.join(folder)
        if not record.exists():
            self.ended_badly(folder)
            if self.launcher.name in ("local", "allocation"):
                raise Stop(f"the probe ended without a verdict: see "
                           f"{folder}/job.out")
            raise Stop("the probe comes first: launch again when it has "
                       "ended", UNFINISHED)
        return json.loads(record.read_text())

    def ended_badly(self, folder: Path) -> None:
        """A probe's verdict other than its record: said once, and moved
        away, so that the next launch tries again."""
        for name in ("refused.json", "cell_failed.json"):
            if (folder / name).exists():
                why = json.loads((folder / name).read_text())["why"]
                self.move_away(folder, "probe", why)
                raise Stop(f"the probe: {'; '.join(why)}", REFUSED)

    # -- what ran beside a cell, and what it takes --------------------------

    def timeline(self, run_id: str, cell: str, event: str,
                 at: Optional[float] = None) -> None:
        with open(self.root / "timeline.jsonl", "a") as handle:
            handle.write(json.dumps({"run_id": run_id, "cell": cell,
                                     event: at or time.time()}) + "\n")

    def note_concurrency(self, cell: dict, folder: Path) -> None:
        """How many cells ran beside this one: every other cell whose span
        overlapped its own, and the most at one time (the driver's clock:
        under Slurm per cell, a job's end is when the driver saw it)."""
        job = json.loads((folder / "job.json").read_text())
        spans: Dict[str, list] = {}
        path = self.root / "timeline.jsonl"
        for line in path.read_text().splitlines() if path.exists() else ():
            row = json.loads(line)
            span = spans.setdefault(row["run_id"], [row["cell"], None, None])
            if "start" in row:
                span[1] = row["start"]
            if "end" in row:
                span[2] = row["end"]
        if job["run_id"] not in spans:
            return
        _, start, end = spans[job["run_id"]]
        end = end or time.time()
        others = [(s, e or time.time(), name)
                  for run_id, (name, s, e) in spans.items()
                  if run_id != job["run_id"] and name != "probe"
                  and s is not None and s < end and (e is None or e > start)]
        edges = sorted([(max(s, start), 1) for s, _, _ in others]
                       + [(min(e, end), -1) for _, e, _ in others])
        now = most = 0
        for _, step in edges:
            now += step
            most = max(most, now)
        submitted = folder / "submitted.json"
        write_at_once(folder / "concurrency.json", {
            "beside": sorted({name for _, _, name in others}),
            "beside_max": most, "allocation": job.get("allocation"),
            "gpu": (json.loads(submitted.read_text()).get("gpu")
                    if submitted.exists() else None),
            "seconds": round(end - start, 1)})

    def disk(self) -> List[dict]:
        """Each quota of the site: what the grid's own folders (and a
        scratch directory on that filesystem) take of it."""
        scratch = self.site.get("scratch")
        places = [self.root, Path(os.path.expanduser(os.path.expandvars(
            scratch))) if scratch else None]
        return [{"path": q["path"], "budget": q["budget_bytes"],
                 "used": used_bytes(places, Path(os.path.expanduser(
                     q["path"])))} for q in self.site.get("quota", ())]

    def cell_bytes(self) -> int:
        """The largest finished cell's folder, or the site's guess."""
        sizes = [used_bytes([path.parent], path.parent)
                 for path in self.root.glob("cells/*/cell.json")]
        return max(sizes) if sizes else self.site.get(
            "cell_bytes_guess", CELL_BYTES_GUESS)

    def over_quota(self, cells: int) -> Optional[str]:
        """Why ``cells`` more of the largest size would not fit."""
        size = self.cell_bytes()
        for q in self.disk():
            if q["used"] + cells * size > q["budget"]:
                return (f"the quota under {q['path']}: the grid's folders "
                        f"use {gb(q['used'])} of {gb(q['budget'])}, and "
                        f"{cells} more cells of {size / 1e6:.1f} MB would "
                        "pass it")
        return None

    def report_size(self, cell: dict, folder: Path) -> None:
        size = used_bytes([folder], folder)
        line = f"{cell['name']}: {size / 1e6:.1f} MB"
        largest = self.cell_bytes()
        for q in self.disk():
            left = q["budget"] - q["used"]
            line += (f"; the quota under {q['path']}: {gb(q['used'])} of"
                     f" {gb(q['budget'])} used, room for about "
                     f"{max(0, left // max(largest, 1))} more cells of "
                     f"{largest / 1e6:.1f} MB")
        say(line)

    def scan_slurm_files(self) -> None:
        """The job scripts and what Slurm wrote, which no job's own search
        sees whole: the last lines come after the job ended."""
        from grid_services import find_keys

        if not self.secrets:
            return
        found = [str(path.relative_to(self.root)) for path in sorted(
            p for pattern in ("allocations/*.sh", "allocations/*.out",
                              "cells/*/job.sh", "cells/*/job.out",
                              "set_aside/*/job.sh", "set_aside/*/job.out")
            for p in self.root.glob(pattern))
            if path.name in find_keys(path.parent, self.secrets,
                                      only=path.name)]
        if found:
            raise Stop(f"the key is in {', '.join(found)}: redact it before "
                       "anything is copied")

    # -- users a cell may lack ----------------------------------------------

    def lost(self, cell: dict) -> List[int]:
        """The users the user has said this cell may lack."""
        path = self.root / "lost.json"
        known = json.loads(path.read_text()) if path.exists() else {}
        return known.get(cell["name"], [])

    def accept_lost(self) -> None:
        """``--accept-lost CELL:USER``: a user who failed and would fail
        again (the answers are greedy) does not keep the whole grid from
        its judge. Only after that user's trial did fail in that cell;
        whether it may be said at all is the pre-registration's."""
        path = self.root / "lost.json"
        known = json.loads(path.read_text()) if path.exists() else {}
        for text in self.new_lost:
            name, _, user = text.rpartition(":")
            if user.isdigit() and int(user) in known.get(name, []):
                self.rerun.add(name)
                continue
            note = self.root / "aside" / f"{name}.json"
            why = json.loads(note.read_text())["why"] if note.exists() \
                else []
            if not user.isdigit() or not any(
                    f"user {user} failed" in w for w in why):
                raise Stop(f"--accept-lost {text}: no record that this "
                           "user's trial failed in this cell", REFUSED)
            if (self.root / "cells" / name).exists():
                raise Stop(f"--accept-lost {text}: the cell's job runs or "
                           "has ended since: launch without this first",
                           REFUSED)
            known[name] = sorted({*known.get(name, []), int(user)})
            self.rerun.add(name)
        if self.new_lost:
            write_at_once(path, known)

    # -- a word is given once -----------------------------------------------

    def reruns(self) -> Dict[str, List[str]]:
        """``{cell: the prefixes whose --rerun was answered}``: the same
        command given again to take in what ended pays for no cell
        twice."""
        path = self.root / "reruns.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def note_rerun(self, name: str, prefix: str, done: bool) -> None:
        known = self.reruns()
        prefixes = {*known.get(name, [])}
        (prefixes.add if done else prefixes.discard)(prefix)
        write_at_once(self.root / "reruns.json",
                      {**known, name: sorted(prefixes)})

    # -- a cell's state -----------------------------------------------------

    def folder(self, cell: dict) -> Path:
        return self.root / "cells" / cell["name"]

    def results(self, cell: dict) -> Path:
        return self.folder(cell) / f"results_{cell['method']}.json"

    def state(self, cell: dict) -> str:
        """``absent``, ``complete``, ``refused``, ``failed``,
        ``interrupted``, or why the cell is set aside. A cell whose job
        still runs is not asked."""
        folder = self.folder(cell)
        note = self.root / "aside" / f"{cell['name']}.json"
        if not folder.exists():
            if note.exists():
                return "set aside: " + "; ".join(
                    json.loads(note.read_text())["why"])
            return "absent"
        mark = folder / "cell.json"
        if not mark.exists():
            for name, state in (("cell_failed.json", "failed"),
                                ("refused.json", "refused")):
                if (folder / name).exists():
                    return state
            return "interrupted"
        record = json.loads(mark.read_text())
        expected = {"role": self.role, "name": cell["name"],
                    "sha256": cell["sha256"], "users": cell["users"],
                    "commits": self.frozen["commits"],
                    "lost": self.lost(cell)}
        for key, value in expected.items():
            if record.get(key) != value:
                return f"another cell's: its {key} differs"
        results = self.results(cell)
        if not results.exists() or sha256(results) != record["results"]:
            return "its results are not those that were checked"
        return "complete"

    def move_away(self, folder: Path, name: str, why: List[str]) -> None:
        """Never over another."""
        to = self.root / "set_aside" / (
            f"{name}_{datetime.now():%Y%m%dT%H%M%S%f}")
        to.parent.mkdir(parents=True, exist_ok=True)
        write_at_once(folder / "why.json", why)
        shutil.move(str(folder), str(to))

    def set_aside(self, cell: dict, why: List[str]) -> None:
        """Out of the way, and not to be run again by itself."""
        self.move_away(self.folder(cell), cell["name"], why)
        note = self.root / "aside" / f"{cell['name']}.json"
        note.parent.mkdir(parents=True, exist_ok=True)
        write_at_once(note, {"why": why})
        say(f"SET ASIDE {cell['name']}: {'; '.join(why)}")

    def interruptions(self, cell: dict) -> int:
        return sum(reasons(folder) == ["interrupted"]
                   for folder in self.root.glob(
                       f"set_aside/{cell['name']}_2???????T*"))

    def settle(self, cell: dict) -> Optional[dict]:
        """Take in a job that has ended: a failed one is set aside, one
        that refused or was interrupted leaves the cell as it was. What
        came of a job that did not complete its cell is returned."""
        state, folder = self.state(cell), self.folder(cell)
        if state in ("failed", "refused", "interrupted") or (
                state == "complete"
                and not (folder / "concurrency.json").exists()):
            job = folder / "job.json"
            if job.exists():
                # Seen by this driver, or when its job wrote its last.
                end = getattr(self.launcher, "ended", {}).get(folder) or max(
                    (f.stat().st_mtime for f in (
                        folder / name for name in (
                            "cell.json", "cell_failed.json", "refused.json",
                            "interrupted.json")) if f.exists()),
                    default=None)
                self.timeline(json.loads(job.read_text())["run_id"],
                              cell["name"], "end", end)
        if state == "failed":
            verdict = json.loads((folder / "cell_failed.json").read_text())
            self.note_concurrency(cell, folder)
            self.set_aside(cell, verdict["why"])
            return verdict
        if state == "refused":
            verdict = json.loads((folder / "refused.json").read_text())
            job = json.loads((folder / "job.json").read_text())
            self.move_away(folder, cell["name"], verdict["why"])
            self.note_rerun(cell["name"], job["run_id"].split("-")[0],
                            False)
            return {**verdict, "refused": True}
        if state == "interrupted":
            job = json.loads((folder / "job.json").read_text()) \
                if (folder / "job.json").exists() else {}
            if job.get("allocation") and job["allocation"] != self.allocation \
                    and not never_started(folder):
                # The allocation it ran in ended (cancelled, the node
                # lost): no fault of the cell's, and it runs again.
                self.move_away(folder, cell["name"], ["the allocation ended"])
                (self.root / "aside" / f"{cell['name']}.json").unlink(
                    missing_ok=True)
                say(f"{cell['name']} was cut off when allocation "
                    f"{job['allocation']} ended: it runs again")
                return None
            if never_started(folder):
                job = folder / "job.json"
                prefix = (json.loads(job.read_text())["run_id"].split(
                    "-")[0] if job.exists() else None)
                shutil.rmtree(folder)
                if prefix:
                    self.note_rerun(cell["name"], prefix, False)
                return None
            if self.interruptions(cell):
                self.set_aside(cell, ["interrupted twice"])
            else:
                self.move_away(folder, cell["name"], ["interrupted"])
                (self.root / "aside" / f"{cell['name']}.json").unlink(
                    missing_ok=True)
                say(f"{cell['name']} was interrupted: it runs again")
            return {"why": ["interrupted"], "interrupted": True}
        elif state == "complete":
            (self.root / "aside" / f"{cell['name']}.json").unlink(
                missing_ok=True)
            if not (folder / "concurrency.json").exists():
                self.note_concurrency(cell, folder)
                self.report_size(cell, folder)
        return None

    def settle_all(self) -> None:
        """Take in every job that has ended, deciding nothing."""
        self.frozen = json.loads((self.root / "grid.json").read_text())
        alive = self.launcher.running([self.folder(c) for c in self.plan])
        for cell in self.plan:
            if self.folder(cell) not in alive:
                self.settle(cell)

    # -- money --------------------------------------------------------------

    @staticmethod
    def ledger(folder: Path) -> float:
        """What a job's ledger holds. A line cut short is a user of
        unknown spend: booked at the cell's expected rate."""
        path, total = folder / "spend.jsonl", 0.0
        for line in path.read_text().splitlines() if path.exists() else ():
            try:
                total += json.loads(line)["usd"]
            except ValueError:
                total += json.loads((folder / "job.json").read_text())[
                    "cell"]["rate_usd"]
        return total

    def spent(self, stage: str) -> float:
        """What the stage's cells spent, those set aside included."""
        return sum(self.ledger(path.parent) for path in (
            *self.root.glob("cells/*/job.json"),
            *self.root.glob("set_aside/*/job.json"))
            if json.loads(path.read_text())["cell"].get("stage") == stage)

    def cap(self, cell: dict, running: List[dict]) -> Optional[float]:
        """The cell's own ceiling under its stage's, less what the stage
        spent and what its running cells may still spend."""
        ceiling = self.approved.get(cell["stage"])
        if not cell["paid"] or ceiling is None:
            return None
        held = 0.0
        for other in running:
            if other["paid"] and other["stage"] == cell["stage"]:
                folder = self.folder(other)
                job = json.loads((folder / "job.json").read_text())
                held += max(0.0, (job["cap_usd"] or 0.0)
                            - self.ledger(folder))
        left = ceiling - self.spent(cell["stage"]) - held
        cost = cell["rate_usd"] * cell["users"]
        if cost > left:
            if held:
                return 0.0  # wait for a running cell to settle
            raise Stop(
                f"{cell['name']} is expected to cost ${cost:.2f} and "
                f"${left:.2f} are left of the {cell['stage']} stage's "
                f"${ceiling:.2f}: it would be cut short. Ask for a higher "
                "ceiling", CEILING, drain=True)
        return round(min(left, CELL_CEILING * cost), 4)

    # -- the run ------------------------------------------------------------

    def launch(self, folder: Path, cell: dict, role: Optional[str] = None,
               expected: Optional[dict] = None, cap: Optional[float] = None,
               commits: Optional[dict] = None) -> None:
        """Write the job and start it."""
        folder.mkdir(parents=True, mode=0o700)
        stamp = f"{datetime.now():%Y%m%d%H%M%S%f}"
        write_at_once(folder / "job.json", {
            "role": role or self.role, "dry": self.role == "dry_run",
            "where": self.launcher.name,
            "cell": cell, "run_id": f"{self.prefix}-{stamp}--{cell['name']}",
            "commits": commits or self.frozen["commits"],
            "driver": self.driver, "site": self.site, "cap_usd": cap,
            "expected": (self.frozen["expected"] if expected is None
                         else expected),
            "local_models": self.local_models, "models": self.models,
            "lost": self.lost(cell), "allocation": self.allocation})
        self.timeline(json.loads((folder / "job.json").read_text())[
            "run_id"], cell["name"], "start")
        say(f"start {cell['name']} ({cell['users']} users, about "
            f"{cell['users'] * cell['seconds'] / 3600:.1f} h)")
        self.launcher.start(folder, cell)

    def run(self) -> int:
        """One pass: take in what has ended, then start what may start.
        Locally each start waits for its end."""
        self.root.mkdir(parents=True, exist_ok=True)
        self.freeze()
        unknown = {*self.rerun, *(t.rpartition(":")[0] for t in
                                  self.new_lost)} - {
            c["name"] for c in self.todo}
        if unknown:
            raise Stop(f"no such cell: {sorted(unknown)}", REFUSED)
        self.accept_lost()
        folders = {self.folder(c): c for c in self.plan
                   if self.folder(c).exists()}
        alive = self.launcher.running(list(folders))
        if alive and self.launcher.name == "local":
            raise Stop("an earlier launch's job still runs (process groups "
                       f"{sorted(p for f in alive for p in _pids(f))}): stop "
                       "it first", REFUSED)
        running = [cell for folder, cell in folders.items()
                   if folder in alive]
        for cell in self.plan:
            if cell not in running:
                self.judge_verdict(cell, self.settle(cell))
        answered = {name for name, prefixes in self.reruns().items()
                    if self.prefix in prefixes}
        for name in sorted(self.rerun & answered):
            say(f"--rerun {name} was answered under prefix {self.prefix}: "
                "a new prefix runs it again")
        self.rerun -= answered
        finished, passed_over, waiting = 0, [], False
        for cell in self.todo:
            if cell in running:
                continue
            state = self.state(cell)
            if state == "complete":
                finished += 1
                continue
            if state != "absent":
                if cell["name"] not in self.rerun:
                    passed_over.append(f"{cell['name']}: {state}")
                    continue
            if cell["paid"] and self.role != "dry_run":
                if self.free_only:
                    passed_over.append(f"{cell['name']}: paid")
                    continue
                if cell["stage"] not in self.approved \
                        and self.launcher.name == "allocation":
                    # Nobody is there to say yes: passed over.
                    passed_over.append(f"{cell['name']}: paid, and stage "
                                       f"{cell['stage']} is not approved")
                    continue
                if cell["stage"] not in self.approved:
                    if running:
                        waiting = True
                        break
                    raise Stop(
                        f"{cell['name']} calls Azure and stage "
                        f"{cell['stage']} is not approved: no call was made "
                        "for it. After the user's yes, relaunch with "
                        f"GRID_SPEND_APPROVED={cell['stage']}:<dollars>",
                        NOT_APPROVED)
            if len(running) >= self.launcher.parallel or (
                    cell["paid"] and sum(c["paid"] for c in running)
                    >= self.launcher.paid_parallel):
                waiting = True
                break
            # A cell whose timing is measured runs with none beside it.
            if running and (cell.get("alone") or any(
                    c.get("alone") for c in running)):
                waiting = True
                break
            over = self.over_quota(len(running) + 1)
            if over:
                if running:
                    waiting = True
                    break
                raise Stop(over, drain=True)
            self.check_code()
            cap = self.cap(cell, running)
            if cap == 0.0:
                waiting = True
                break
            if self.folder(cell).exists():
                # Remembered: its job can still refuse to start.
                self.set_aside(cell, [state])
            if cell["name"] in self.rerun:
                self.note_rerun(cell["name"], self.prefix, True)
                self.rerun.discard(cell["name"])
            self.launch(self.folder(cell), cell, cap=cap)
            if self.launcher.name != "local":
                running.append(cell)
                continue
            verdict = self.settle(cell)
            if verdict and verdict.get("interrupted"):
                raise Stop(f"{cell['name']} was interrupted: see its "
                           "job.out under set_aside")
            self.judge_verdict(cell, verdict)
            if verdict is None:
                finished += 1
                say(f"done {cell['name']}")
        summary = (f"{finished} of {len(self.todo)} cells complete"
                   + (f", {len(running)} queued or running" if running
                      else ""))
        # Said when it changed: an allocation looks every few seconds.
        if getattr(self.launcher, "said", None) != summary:
            say(summary)
            self.launcher.said = summary
        if getattr(self.launcher, "said_over", None) != passed_over:
            for line in passed_over:
                say(f"not run: {line}")
            self.launcher.said_over = passed_over
        if finished == len(self.todo):
            return DONE
        return UNFINISHED if running or waiting else STOPPED

    def in_a_row(self) -> int:
        """The cells that failed or were cut short since the last one that
        completed, in the order their jobs ended, over every pass and
        launch."""
        names = {c["name"] for c in self.plan}
        ended = [(json.loads(path.read_text())["ended_at"], None)
                 for path in self.root.glob("cells/*/cell.json")]
        for folder in self.root.glob("set_aside/*"):
            name, _, stamp = folder.name.rpartition("_")
            if name not in names:
                continue  # a probe's
            if reasons(folder) == ["the allocation ended"]:
                continue  # no fault of the cell's
            for file, key in (("cell_failed.json", "ended_at"),
                              ("interrupted.json", "at")):
                if (folder / file).exists():
                    ended.append((json.loads(
                        (folder / file).read_text())[key], name))
                    break
            else:
                # Lost with its node: known when it was moved away.
                if "interrupted" in reasons(folder)[0]:
                    ended.append((datetime.strptime(
                        stamp, "%Y%m%dT%H%M%S%f").astimezone(
                        timezone.utc).isoformat(), name))
        failed = set()
        for _, name in sorted(ended, key=lambda e: e[0], reverse=True):
            if name is None:
                break
            failed.add(name)
        return len(failed)

    def judge_verdict(self, cell: dict, verdict: Optional[dict]) -> None:
        """Whether a job that did not complete its cell ends the run."""
        if verdict is None:
            return
        why = "; ".join(verdict["why"])
        if verdict.get("refused"):
            raise Stop(f"{cell['name']} did not start: {why}", REFUSED,
                       drain=True)
        if verdict.get("ceiling"):
            raise Stop(f"{cell['name']}: its ceiling, twice the expected "
                       f"cost or what was left of the {cell['stage']} "
                       "stage's: ask", CEILING, drain=True)
        if verdict.get("stop"):
            raise Stop(f"{cell['name']}: {why}")
        failed = self.in_a_row()
        if failed >= IN_A_ROW:
            raise Stop(f"{failed} cells failed or cut short in a row: look "
                       "before going on", drain=True)


def gb(size: float) -> str:
    return f"{size / 1e9:.3f} GB"


def expectation(probe: dict) -> dict:
    """What every cell of the grid must meet, from a probe."""
    return {"kind": probe["hardware"]["kind"], "server": probe["server"],
            "runners": probe["runners"]}


def allocate(make, launcher) -> int:
    """Inside an allocation: pass after pass until the stage has ended or
    cannot go on; between passes wait for a job to end, and watch the
    quota. It asks nobody anything. Slurm's own files are searched for
    the key at the start and at every end."""
    grid = make()
    grid.scan_slurm_files()
    looked = [time.monotonic()]

    def quota() -> None:
        if time.monotonic() - looked[0] < QUOTA_SECONDS:
            return
        looked[0] = time.monotonic()
        for q in grid.disk():
            if q["used"] > q["budget"]:
                raise Stop(f"the quota under {q['path']}: the grid's "
                           f"folders use {gb(q['used'])}, over its "
                           f"{gb(q['budget'])}")

    try:
        while True:
            grid = make()
            try:
                status = grid.run()
            except Stop as e:
                if not e.drain:
                    raise
                say(f"STOP: {e}. The running cells finish first")
                launcher.drain(quota)
                make().settle_all()
                status = e.status
            if status != UNFINISHED:
                break
            launcher.wait(WAIT_SECONDS)
            quota()
    except BaseException:
        launcher.stop()
        try:
            grid.scan_slurm_files()
        except Stop as e:
            say(f"STOP: {e}")
        raise
    grid.scan_slurm_files()  # a key found ends the job STOPPED
    return status


def reasons(folder: Path) -> List[str]:
    """Why a folder was set aside; one that does not say was cut short."""
    path = folder / "why.json"
    return json.loads(path.read_text()) if path.exists() else [
        "interrupted"]


def never_started(folder: Path) -> bool:
    """A job written with ``--no-submit`` and never submitted."""
    return not any((folder / name).exists() for name in (
        "submitted.json", "job.out", "claimed"))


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
        done = subprocess.run([str(PYTHON), *command], cwd=AIOS,
                              capture_output=True, text=True)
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
    if args.role == "grid" and args.root:
        raise Stop("the grid has one folder, results/grid: its ledgers are "
                   "there", REFUSED)
    if args.role == "check" and not args.only and not args.probe:
        raise Stop("a check needs --only CELL", REFUSED)
    try:
        check_tags(args)
    except GitFailed as e:
        raise Stop(str(e), REFUSED)


def check_tags(args) -> None:
    """No tracked change, and the grid's code at its tag; a git error is
    said as one (Subtask 23c)."""
    for repo, _ in CODE.values():
        if differs(repo, "HEAD"):
            raise Stop(f"{repo} has tracked changes", REFUSED)
    if args.role == "grid":
        first = not (CEREBRUM / "results" / "grid" / "grid.json").exists()
        for name, (repo, paths) in CODE.items():
            if first:
                paths = [*DRIVER[name][1], *(
                    p for p in paths if not p.endswith("/grid.py"))]
            tagged = git(repo, "rev-parse", "--verify", "-q",
                         f"refs/tags/{TAG}^{{commit}}")
            if tagged.returncode == 1:
                raise Stop(f"no tag {TAG} in {repo}: the grid's "
                           "pre-registration (Subtask 23) comes first",
                           REFUSED)
            if tagged.returncode:
                raise GitFailed(f"git rev-parse in {repo} failed (exit "
                                f"{tagged.returncode}): "
                                f"{tagged.stderr.strip()[-300:]}")
            if differs(repo, tagged.stdout.strip(), "--", *paths):
                raise Stop(f"{repo}: its code is not {TAG}'s", REFUSED)


def check_quota_root(root: Path, site: dict) -> None:
    """With quotas named, the grid's folder must be under one: else it
    fills another (the home directory) while the named one measures
    nothing."""
    quotas = [Path(os.path.expanduser(q["path"])).resolve()
              for q in site.get("quota", ())]
    found = Path(os.path.realpath(root))
    if quotas and not any(found == q or q in found.parents
                          for q in quotas):
        raise Stop(f"{root} ({found}) is under no quota of the site: "
                   f"{', '.join(map(str, quotas))}", REFUSED)


def given_approvals(args) -> Dict[str, float]:
    """The user's yes: ``--approve``, and outside an allocation also
    ``GRID_SPEND_APPROVED``. Inside one, only what the script was given:
    ``--export=NONE`` loads the login profile, where a yes is none."""
    given = list(args.approve)
    if args.where != "allocation":
        given.append(os.environ.get("GRID_SPEND_APPROVED", ""))
    return approvals(",".join(given))


def key_values(site: dict, plan: List[dict], approved: Dict[str, float],
               args) -> List[str]:
    """The key's values when a paid cell may run, to look for in what
    Slurm writes; read here, held in this process only."""
    from grid_services import ServiceError, read_keys, secret_values

    paid = [c for c in plan if c["paid"] and c["stage"] in approved
            and (args.stage is None or c["stage"] == args.stage)]
    if not paid or args.role == "dry_run":
        return []
    try:
        return secret_values(read_keys(Path(site["env_file"])))
    except ServiceError as e:
        raise Stop(f"a paid stage is approved and the key file is not "
                   f"usable: {e}", REFUSED)


def submit_allocation(root: Path, args, site: dict) -> int:
    """One job for a stage: write its script and give it to sbatch, unless
    one of this folder's is already queued or running."""
    if args.role == "grid" and not args.stage:
        raise Stop("an allocation runs one stage: --stage", REFUSED)
    name = allocation_name(root)
    if not args.no_submit:
        try:
            queued = subprocess.run(
                ["squeue", "--noheader", "--me", "--format=%j"],
                capture_output=True, text=True, env=Slurm.environment())
        except FileNotFoundError:
            raise Stop("no squeue here: submit from a login node, or "
                       "write the script with --no-submit", REFUSED)
        if queued.returncode:
            raise Stop(f"squeue: {queued.stderr.strip()[-500:]}")
        if name in queued.stdout.split():
            raise Stop(f"a job for {root} is queued or running ({name}): "
                       "one at a time", REFUSED)
    argv = ["--role", args.role, "--prefix", args.prefix]
    for flag, values in (("--stage", [args.stage] if args.stage else []),
                         ("--approve", args.approve),
                         ("--only", args.only or []),
                         ("--rerun", args.rerun or []),
                         ("--accept-lost", args.accept_lost or []),
                         ("--users", [str(args.users)] if args.users
                          else [])):
        for value in values:
            argv += [flag, value]
    if args.free_only:
        argv.append("--free-only")
    if args.probe:
        argv.append("--probe")
    path = allocation_script(root, args.site.absolute(), site, argv)
    if args.no_submit:
        say(f"not submitted: sbatch {path}")
        return DONE
    done = subprocess.run(["sbatch", "--parsable", str(path)],
                          capture_output=True, text=True,
                          env=Slurm.environment())
    job = job_id(done)
    say(f"submitted {path.name} as job {job}: its log is "
        f"{root}/allocations/slurm-{job}.out")
    return DONE


def hold(root: Path):
    """The folder's one launch, held while the handle is open."""
    root.mkdir(parents=True, exist_ok=True)
    handle = open(root / "lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise Stop("another launch holds this folder", REFUSED)
    return handle


def handle_signals() -> None:
    """End the run in order on a signal. One that was ignored at the start
    stays ignored: ``nohup`` ignores the terminal's hang-up."""
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        if signal.getsignal(sig) is not signal.SIG_IGN:
            signal.signal(sig, _interrupted)


def _interrupted(signum, frame):
    raise KeyboardInterrupt


def main(argv=None) -> int:
    os.environ.update(direct(os.environ))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--role", required=True,
                        choices=("grid", "check", "dry_run"))
    parser.add_argument("--root", type=Path)
    parser.add_argument("--prefix")
    parser.add_argument("--where", choices=("local", "slurm",
                                             "allocation"),
                        default="local",
                        help="allocation: inside one Slurm job, one cell "
                             "per GPU (what --submit-allocation runs)")
    parser.add_argument("--submit-allocation", action="store_true",
                        help="with --where slurm: one job for the stage, "
                             "N GPUs of one kind on one node")
    parser.add_argument("--stage", choices=("v1", "core", "rest"),
                        help="run this stage's cells only")
    parser.add_argument("--approve", action="append", default=[],
                        metavar="STAGE:DOLLARS",
                        help="the user's yes for a stage, as "
                             "GRID_SPEND_APPROVED")
    parser.add_argument("--site", type=Path)
    parser.add_argument("--no-submit", action="store_true",
                        help="write the Slurm job scripts, submit none")
    parser.add_argument("--follow", action="store_true",
                        help="Slurm: go on until every cell has ended")
    parser.add_argument("--probe", action="store_true",
                        help="run the probe job alone")
    parser.add_argument("--only", action="append",
                        help="run these cells only (a check, a dry run)")
    parser.add_argument("--users", type=int)
    parser.add_argument("--rerun", action="append", metavar="CELL")
    parser.add_argument("--accept-lost", action="append",
                        metavar="CELL:USER",
                        help="run the cell again and let this user, whose "
                             "trial failed in it, be lost")
    parser.add_argument("--free-only", action="store_true")
    parser.add_argument("--statement", action="store_true",
                        help="print the cost and time statement and stop")
    args = parser.parse_args(argv)
    root = (args.root or CEREBRUM / "results" / {
        "grid": "grid", "check": "grid_check", "dry_run": "grid_dry_run",
    }[args.role]).absolute()
    launcher = lock = None
    try:
        ledgers = sorted((*root.glob("cells/*/spend.jsonl"),
                          *root.glob("set_aside/*/spend.jsonl")))
        done = cerebrum("statement", *(
            word for path in ledgers for word in ("--ledger", str(path))))
        if done.returncode:
            raise Stop(f"grid statement: {done.stderr[-500:]}", REFUSED)
        print(done.stdout, flush=True)
        if args.statement:
            return DONE
        check_role(args)
        if not re.fullmatch(r"[a-z0-9]{1,12}", args.prefix or ""):
            raise Stop("--prefix: 1 to 12 of a-z and 0-9", REFUSED)
        if args.role == "grid" and args.only:
            raise Stop("--only is a check's or a dry run's: the grid runs "
                       "in its decided order", REFUSED)
        if (args.where != "local") != bool(args.site):
            raise Stop("--where slurm or allocation and --site FILE go "
                       "together", REFUSED)
        if args.submit_allocation and args.where != "slurm":
            raise Stop("--submit-allocation is --where slurm's", REFUSED)
        if args.where == "allocation" and args.role == "grid" \
                and not args.stage:
            raise Stop("an allocation runs one stage: --stage", REFUSED)
        approved = given_approvals(args)
        if args.where != "local":
            site = load_site(args.site, check_paths=True)
            check_quota_root(root, site)
            if args.submit_allocation:
                launcher = None
            elif args.where == "slurm":
                launcher = Slurm(site, not args.no_submit)
            else:
                launcher = Allocation(
                    site, allocation_gpus(),
                    os.environ.get("SLURM_JOB_ID")
                    or f"local{os.getpid()}")
            if args.role == "dry_run":
                site = {**DRY_SITE, **{k: site[k] for k in (
                    "scratch", "slurm", "quota", "cell_bytes_guess")
                    if k in site}}
        else:
            site = DRY_SITE if args.role == "dry_run" else LOCAL_SITE
            launcher = Local()
            launcher.claim()
        preflight()
        plan = load_plan(args.users)
        if args.only:
            names = {c["name"] for c in plan}
            unknown = set(args.only) - names
            if unknown:
                raise Stop(f"no such cell: {sorted(unknown)}", REFUSED)
            plan = [c for c in plan if c["name"] in args.only]
        elif args.role == "check":
            plan = [c for c in plan if not c["paid"]]
        if args.role == "check" and any(c["paid"] for c in plan):
            raise Stop("a check runs free cells only", REFUSED)
        if args.role == "dry_run":
            plan = dry(plan)
        if args.submit_allocation:
            # Its cells and the site are checked here, not on the node.
            return submit_allocation(root, args, load_site(
                args.site, check_paths=True))
        lock = hold(root)
        handle_signals()
        # The code this process runs, over all its passes.
        driver = Grid.commits(DRIVER)
        secrets = key_values(site, plan, approved, args)

        def make():
            return Grid(root, args.role, args.prefix, plan, approved, site,
                        launcher, users=args.users, rerun=args.rerun,
                        free_only=args.free_only, lost=args.accept_lost,
                        driver=driver, stage=args.stage, secrets=secrets)

        if args.where == "allocation":
            say(f"allocation {launcher.allocation}: {launcher.parallel} "
                f"GPUs ({', '.join(launcher.gpus)})")
            if not args.probe:
                return allocate(make, launcher)
        while True:
            grid = make()
            if args.probe:
                say(json.dumps(grid.probe(graph=True), indent=1))
                return DONE
            try:
                status = grid.run()
            except Stop as e:
                if e.status != UNFINISHED:
                    raise
                say(str(e))
                status = UNFINISHED
            if status != UNFINISHED or not args.follow or args.no_submit:
                return status
            time.sleep(FOLLOW_SECONDS)
    except Stop as e:
        say(f"STOP: {e}")
        return e.status
    except KeyboardInterrupt:
        say("STOP: interrupted")
        return STOPPED
    finally:
        if launcher is not None:
            launcher.stop()
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())

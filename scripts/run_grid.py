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
    AIOS, CEREBRUM, CODE, DRIVER, DRY_EXTRACTOR, DRY_MODELS, cerebrum, git,
    same_code, say, write_at_once,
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

LOCAL_SITE = {
    "ollama": {"binary": "ollama", "models": "~/.ollama/models"},
    "neo4j": {"docker": NEO4J_IMAGE},
    "env_file": str(AIOS / ".env"), "scratch": None}
# A dry run's model server is the stub, its database the container's.
DRY_SITE = {**LOCAL_SITE, "ollama": {"url": "http://localhost:11434"},
            "neo4j": {"given": True}}
SLURM_KEYS = {"partition": str, "account": str, "gres": str, "cpus": int,
              "mem_gb": int, "max_hours": (int, float), "max_jobs": int,
              "max_paid_jobs": int, "extra": list}
SITE_KEYS = {"ollama": dict, "neo4j": dict, "env_file": str,
             "scratch": (str, type(None)), "slurm": dict}


class Stop(Exception):
    """End the run now: ``status`` and why."""

    def __init__(self, why: str, status: int = STOPPED):
        super().__init__(why)
        self.status = status


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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


def load_site(path: Path) -> dict:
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
        # A job that was killed outright stopped nothing, and what it
        # started has sessions of its own: a harness would go on spending.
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
        if hours > o["max_hours"]:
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
                 f"--time={minutes // 60}:{minutes % 60:02d}:00",
                 # Three minutes to stop and pack up before the limit.
                 "--signal=B:TERM@180",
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
        if done.returncode:
            raise Stop(f"sbatch: {done.stderr.strip()[-500:]}")
        job = done.stdout.strip().split(";")[0]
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


# -- one launch ---------------------------------------------------------------

class Grid:
    """One launch of the driver over one folder."""

    def __init__(self, root: Path, role: str, prefix: str, plan: List[dict],
                 approved: Dict[str, float], site: dict, launcher,
                 users: Optional[int] = None,
                 rerun: Optional[List[str]] = None, free_only: bool = False,
                 lost: Optional[List[str]] = None,
                 driver: Optional[Dict[str, str]] = None):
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

    @staticmethod
    def commits(where) -> Dict[str, str]:
        return {name: git(repo, "rev-parse", "HEAD").stdout.strip()
                for name, (repo, _) in where.items()}

    # -- what a folder is bound to ------------------------------------------

    def freeze(self) -> None:
        """Bind the folder to its role, code, plan and machine at its
        first launch, and refuse a later one that differs."""
        path = self.root / "grid.json"
        now = {"role": self.role, "users": self.users,
               "where": self.launcher.name,
               "plan": {c["name"]: c["sha256"] for c in self.plan}}
        if not path.exists():
            probe = self.probe()
            write_at_once(path, {
                **now, "commits": self.commits(CODE), "expected": {
                    "kind": probe["hardware"]["kind"],
                    "server": probe["server"],
                    "runners": probe["runners"]}})
        self.frozen = json.loads(path.read_text())
        for key, value in now.items():
            if self.frozen[key] != value:
                raise Stop(f"{path}: this folder was started with another "
                           f"{key}: its cells and new ones are not one grid",
                           REFUSED)
        self.check_code()

    def check_code(self) -> None:
        if self.role == "dry_run":
            return
        changed = same_code(self.frozen["commits"])
        if changed:
            raise Stop("the code the cells run on changed since the first "
                       f"cell ({', '.join(changed)}): its cells and new "
                       "ones are not comparable", REFUSED)
        if same_code(self.driver, DRIVER):
            raise Stop("the driver changed since this launch began: launch "
                       "again", REFUSED)

    def probe(self, graph: bool = False) -> dict:
        """What the folder's machine is, from a job of its own; with
        ``graph`` it starts a database too, as when a cell needs one."""
        folder = self.root / "probe"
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
        if not record.exists():
            self.ended_badly(folder)
            if self.launcher.name == "local":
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
        if state == "failed":
            verdict = json.loads((folder / "cell_failed.json").read_text())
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
        return None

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
                "ceiling", CEILING)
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
            "lost": self.lost(cell)})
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
            c["name"] for c in self.plan}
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
        for cell in self.plan:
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
        say(f"{finished} of {len(self.plan)} cells complete"
            + (f", {len(running)} queued or running" if running else ""))
        for line in passed_over:
            say(f"not run: {line}")
        if finished == len(self.plan):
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
            raise Stop(f"{cell['name']} did not start: {why}", REFUSED)
        if verdict.get("ceiling"):
            raise Stop(f"{cell['name']}: its ceiling, twice the expected "
                       f"cost or what was left of the {cell['stage']} "
                       "stage's: ask", CEILING)
        if verdict.get("stop"):
            raise Stop(f"{cell['name']}: {why}")
        failed = self.in_a_row()
        if failed >= IN_A_ROW:
            raise Stop(f"{failed} cells failed or cut short in a row: look "
                       "before going on")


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
    for repo, _ in CODE.values():
        if git(repo, "diff", "--quiet", "HEAD").returncode:
            raise Stop(f"{repo} has tracked changes", REFUSED)
    if args.role == "grid":
        first = not (CEREBRUM / "results" / "grid" / "grid.json").exists()
        for name, (repo, paths) in CODE.items():
            if first:
                paths = [*DRIVER[name][1], *(
                    p for p in paths if not p.endswith("/grid.py"))]
            tagged = git(repo, "rev-parse", "--verify", "-q",
                         f"refs/tags/{TAG}^{{commit}}")
            if tagged.returncode:
                raise Stop(f"no tag {TAG} in {repo}: the grid's "
                           "pre-registration (Subtask 23) comes first",
                           REFUSED)
            if git(repo, "diff", "--quiet", tagged.stdout.strip(), "--",
                   *paths).returncode:
                raise Stop(f"{repo}: its code is not {TAG}'s", REFUSED)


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
    parser.add_argument("--where", choices=("local", "slurm"),
                        default="local")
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
        if (args.where == "slurm") != bool(args.site):
            raise Stop("--where slurm and --site FILE go together", REFUSED)
        if args.where == "slurm":
            site = load_site(args.site)
            launcher = Slurm(site, not args.no_submit)
            if args.role == "dry_run":
                site = {**DRY_SITE, "scratch": site.get("scratch")}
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
        approved = approvals(os.environ.get("GRID_SPEND_APPROVED", ""))
        lock = hold(root)
        handle_signals()
        # The code this process runs, over all its passes.
        driver = Grid.commits(DRIVER)
        while True:
            grid = Grid(root, args.role, args.prefix, plan, approved, site,
                        launcher, users=args.users, rerun=args.rerun,
                        free_only=args.free_only, lost=args.accept_lost,
                        driver=driver)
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

"""Run the full grid's judge window (NeurIPS Subtask 23a;
docs/FULL_GRID.md, "The judge window"): Cerebrum's ``grid_judge.py`` with
a kernel of its own for the primary judge's calls.

    .venv/bin/python scripts/run_grid_judge.py --window w1

prints what the window would cost and stops: no judge is called without
the user's yes for that judge, given as ``--approve gpt-5.4:85`` (then
``--approve claude-sonnet-5.5:55``). The module refuses a grid with an
unfinished cell. The kernel runs with memory off; config.yaml is put back
at the end.
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run_grid  # noqa: E402


def module(args) -> list:
    return [str(run_grid.CEREBRUM / ".venv/bin/python"), "-m",
            "benchmarks.shared_memory.grid_judge", *args]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path,
                        default=run_grid.CEREBRUM / "results" / "grid")
    parser.add_argument("--role", default="grid",
                        choices=("grid", "dry_run"))
    parser.add_argument("--window", required=True)
    parser.add_argument("--approve", action="append", default=[])
    parser.add_argument("--batch-id")
    args = parser.parse_args(argv)
    command = module([str(args.root.resolve()), "--role", args.role,
                      "--window", args.window])
    env = dict(os.environ, AIOS_ROOT=str(run_grid.AIOS))
    # First without a yes: what it costs, and every refusal, before a
    # kernel is started.
    first = subprocess.run(command, cwd=run_grid.CEREBRUM, env=env)
    if first.returncode != run_grid.NOT_APPROVED or not args.approve:
        return first.returncode
    processes = run_grid.Processes(dry=False)
    saved, lock = None, None
    run_grid.handle_signals()
    try:
        lock = run_grid.hold_lock()
        run_grid.put_back(json.loads((args.root / "grid.json").read_text())[
            "config_sha256"])
        saved = run_grid.CONFIG.read_bytes()
        run_grid.BACKUP.touch(mode=0o600)
        run_grid.BACKUP.write_bytes(saved)
        done = subprocess.run(
            [str(run_grid.AIOS / ".venv/bin/python"),
             str(run_grid.AIOS / "scripts/set_memory_mode.py"),
             str(run_grid.CONFIG), "--provider", "in-house",
             "--kernel-memory", "off"], cwd=run_grid.AIOS)
        if done.returncode:
            return done.returncode
        with tempfile.TemporaryDirectory() as folder:
            processes.kernel(Path(folder) / "kernel.log")
            for yes in args.approve:
                command += ["--approve", yes]
            if args.batch_id:
                command += ["--batch-id", args.batch_id]
            return subprocess.run(command, cwd=run_grid.CEREBRUM,
                                  env=env).returncode
    except run_grid.Stop as e:
        run_grid.say(f"STOP: {e}")
        return e.status
    except KeyboardInterrupt:
        run_grid.say("STOP: interrupted")
        return run_grid.STOPPED
    finally:
        processes.stop_all()
        if saved is not None:
            run_grid.CONFIG.write_bytes(saved)
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())

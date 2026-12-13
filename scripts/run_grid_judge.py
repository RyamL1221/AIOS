"""Run the full grid's judge window (NeurIPS Subtask 23a;
docs/FULL_GRID.md, "The judge window"): Cerebrum's ``grid_judge.py`` with
a kernel of its own for the primary judge's calls.

    .venv/bin/python scripts/run_grid_judge.py --window w1

prints what the window would cost and stops: no judge is called without
the user's yes for that judge, given as ``--approve gpt-5.4:85`` (then
``--approve claude-sonnet-5.5:55``). The module refuses a grid with an
unfinished cell. The kernel runs with memory off, on a free port and a
config of its own, in a directory removed at the end. ``--env-file`` (the
checkout's ``.env``) must be readable by its owner alone.
"""
import argparse
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grid_services as services  # noqa: E402
import run_grid  # noqa: E402
from grid_job import AIOS, CEREBRUM  # noqa: E402

MODE = ["--provider", "in-house", "--kernel-memory", "off"]
JUDGE = "gpt-5.4:azure"


def module(args) -> list:
    return [str(CEREBRUM / ".venv/bin/python"), "-m",
            "benchmarks.shared_memory.grid_judge", *args]


def main(argv=None) -> int:
    os.environ.update(services.direct(os.environ))
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path,
                        default=CEREBRUM / "results" / "grid")
    parser.add_argument("--role", default="grid",
                        choices=("grid", "dry_run"))
    parser.add_argument("--window", required=True)
    parser.add_argument("--approve", action="append", default=[])
    parser.add_argument("--batch-id")
    parser.add_argument("--env-file", type=Path, default=AIOS / ".env")
    args = parser.parse_args(argv)
    command = module([str(args.root.resolve()), "--role", args.role,
                      "--window", args.window])
    env = dict(os.environ, AIOS_ROOT=str(AIOS))
    # First without a yes: what it costs, and every refusal, before a
    # kernel is started.
    first = subprocess.run(command, cwd=CEREBRUM, env=env)
    if first.returncode != run_grid.NOT_APPROVED or not args.approve:
        return first.returncode
    processes, lock = services.Processes(), None
    run_grid.handle_signals()
    try:
        lock = run_grid.hold(args.root)
        keys = services.read_keys(args.env_file)
        os.umask(0o077)
        logs = args.root.resolve() / "judge_kernel" / args.window
        logs.mkdir(parents=True, exist_ok=True)
        logs.chmod(0o700)
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            try:
                url = services.start_kernel(
                    processes, logs, folder, services.kernel_config(
                        folder, MODE, [JUDGE], "http://localhost:11434"),
                    services.local_env(folder, **keys))
                for yes in args.approve:
                    command += ["--approve", yes]
                if args.batch_id:
                    command += ["--batch-id", args.batch_id]
                status = subprocess.run(
                    command, cwd=CEREBRUM,
                    env={**env, "CEREBRUM_KERNEL_URL": url}).returncode
            finally:
                processes.stop_all()
                leaked = services.find_keys(logs,
                                            services.secret_values(keys))
                if leaked:
                    run_grid.say(f"STOP: the key is in {logs}: "
                                 f"{', '.join(leaked)}. Redact it before "
                                 "anything is copied")
            return run_grid.STOPPED if leaked else status
    except (run_grid.Stop, services.ServiceError) as e:
        run_grid.say(f"STOP: {e}")
        return getattr(e, "status", run_grid.REFUSED)
    except KeyboardInterrupt:
        run_grid.say("STOP: interrupted")
        return run_grid.STOPPED
    finally:
        if lock is not None:
            lock.close()


if __name__ == "__main__":
    sys.exit(main())

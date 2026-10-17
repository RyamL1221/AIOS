#!/usr/bin/env python3
"""Offline driver for the learner's fast loop (Subtask 14).

Applies saved episode logs to a learner sidecar through the same code
path the kernel uses online (``FastLoopSubscriber`` in synchronous
mode), so a replay of a run's log into an empty sidecar reproduces the
statistics the kernel wrote online.

SUBCOMMANDS:
    replay LOG [LOG ...] --sidecar PATH [--namespace N] [--finalize]
                                  Apply the logs (in the order given).
                                  --finalize closes each run seen
                                  (admitted_never_used for memories
                                  never labeled used).
    finalize --sidecar PATH --run-id R [--namespace N]
                                  Close one run.
    compare --sidecar A --other B [--run-id R] [--namespace N]
                                  Exit 0 iff the two sidecars hold the
                                  same fast-loop state (canonical,
                                  timestamp-free snapshot); with
                                  --run-id only that run's trial rows
                                  are compared, plus the aggregates.

Settings (gamma, bin width, miss weights, labeler noise) come from
``memory.gate_learner`` in aios/config/config.yaml unless --defaults.

USAGE:
    python scripts/fast_loop.py replay logs/episodes/run.jsonl \\
        --sidecar /tmp/fl.sqlite
    python scripts/fast_loop.py compare --sidecar online.sqlite \\
        --other replay.sqlite
"""
from __future__ import annotations

import argparse
import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from aios.memory.learner.fast_loop import (  # noqa: E402
    FastLoopConfig,
    finalize_run,
    read_episode_log,
    replay_events,
)
from aios.memory.learner.store import LearnerStore  # noqa: E402


def _config(use_defaults: bool) -> FastLoopConfig:
    if use_defaults:
        return FastLoopConfig()
    try:
        from aios.config.config_manager import config as global_config

        mem = global_config.config.get("memory", {}) or {}
    except Exception:
        mem = {}
    return FastLoopConfig.from_config(mem)


def snapshot_json(store: LearnerStore, run_id=None, namespace=None) -> str:
    return json.dumps(store.fast_loop_snapshot(run_id=run_id,
                                               namespace=namespace),
                      sort_keys=True)


def compare_sidecars(path_a: str, path_b: str, run_id=None,
                     namespace=None) -> tuple:
    """``(equal, differing_sections)`` between two sidecars."""
    a, b = LearnerStore(path_a), LearnerStore(path_b)
    try:
        sa = a.fast_loop_snapshot(run_id=run_id, namespace=namespace)
        sb = b.fast_loop_snapshot(run_id=run_id, namespace=namespace)
    finally:
        a.close()
        b.close()
    diff = [k for k in sorted(set(sa) | set(sb))
            if json.dumps(sa.get(k), sort_keys=True)
            != json.dumps(sb.get(k), sort_keys=True)]
    return not diff, diff


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    rp = sub.add_parser("replay", help="apply episode logs to a sidecar")
    rp.add_argument("logs", nargs="+")
    rp.add_argument("--sidecar", required=True)
    rp.add_argument("--namespace", default=None)
    rp.add_argument("--finalize", action="store_true")
    rp.add_argument("--defaults", action="store_true",
                    help="use built-in settings, not config.yaml")

    fp = sub.add_parser("finalize", help="close one run")
    fp.add_argument("--sidecar", required=True)
    fp.add_argument("--run-id", required=True)
    fp.add_argument("--namespace", default=None)
    fp.add_argument("--defaults", action="store_true")

    cp = sub.add_parser("compare", help="compare two sidecars")
    cp.add_argument("--sidecar", required=True)
    cp.add_argument("--other", required=True)
    cp.add_argument("--run-id", default=None)
    cp.add_argument("--namespace", default=None)

    args = ap.parse_args(argv)
    if args.cmd == "compare":
        equal, diff = compare_sidecars(args.sidecar, args.other,
                                       run_id=args.run_id,
                                       namespace=args.namespace)
        print("EQUAL" if equal else f"DIFFERENT: {', '.join(diff)}")
        return 0 if equal else 1

    cfg = _config(args.defaults)
    store = LearnerStore(args.sidecar)
    try:
        if args.cmd == "finalize":
            n = finalize_run(store, args.namespace, args.run_id, cfg)
            print(f"finalized run {args.run_id}: {n} memories marked "
                  "admitted_never_used")
            return 0
        events = []
        for path in args.logs:
            events.extend(read_episode_log(path))
        out = replay_events(events, store, namespace=args.namespace,
                            config=cfg, finalize=args.finalize)
        print(f"replayed {out['events']} events from {len(args.logs)} "
              f"log(s): {out['trials']} trials in the sidecar for these "
              f"runs, {out['finalized']} memories finalized")
    finally:
        store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())

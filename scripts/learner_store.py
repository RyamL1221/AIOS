#!/usr/bin/env python3
"""Inspect / maintain the gate-learner sidecar store (Subtask 7).

A thin read/maintenance CLI over ``aios.memory.learner.LearnerStore``.
It never writes counters or snapshots — the only mutating action is an
explicit, confirmation-gated ``reset`` of a single namespace.

The store file defaults to ``memory.gate_learner.sidecar_path`` from
``aios/config/config.yaml``; override with ``--path``.

SUBCOMMANDS:
    list                       Show every namespace present in the file.
    summarize [--namespace N]  Row counts per table, the latest snapshot,
                               shadow-memory counts by reason and
                               memory_type, and tier counts for one
                               namespace (default from config).
    reset --namespace N --confirm
                               Delete ALL rows for namespace N. Refuses
                               to run without --confirm.

USAGE:
    python scripts/learner_store.py list
    python scripts/learner_store.py summarize --namespace default
    python scripts/learner_store.py reset --namespace exp1 --confirm
"""
from __future__ import annotations

import argparse
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from aios.memory.learner import LearnerStore


def _resolve_path(explicit: str | None) -> str:
    """Return the store path: --path if given, else config default."""
    if explicit:
        return explicit
    from aios.config.config_manager import config as global_config

    mem = global_config.config.get("memory", {}) or {}
    gl = mem.get("gate_learner", {}) or {}
    path = gl.get("sidecar_path")
    if not path:
        raise SystemExit(
            "No --path given and memory.gate_learner.sidecar_path is "
            "not set in config.yaml."
        )
    return path


def _default_namespace() -> str:
    from aios.config.config_manager import config as global_config

    mem = global_config.config.get("memory", {}) or {}
    gl = mem.get("gate_learner", {}) or {}
    return gl.get("namespace", "default")


def _require_file(path: str) -> None:
    if path != ":memory:" and not os.path.exists(path):
        raise SystemExit(
            f"Store file not found: {path!r}. Nothing has written to "
            "the sidecar yet (it is created lazily on first write)."
        )


def cmd_list(args: argparse.Namespace) -> int:
    path = _resolve_path(args.path)
    _require_file(path)
    store = LearnerStore(path)
    try:
        namespaces = store.list_namespaces()
    finally:
        store.close()
    if not namespaces:
        print(f"(store {path!r} has no rows in any namespace)")
        return 0
    print(f"Namespaces in {path!r}:")
    for ns in namespaces:
        print(f"  {ns}")
    return 0


def cmd_summarize(args: argparse.Namespace) -> int:
    path = _resolve_path(args.path)
    _require_file(path)
    ns = args.namespace or _default_namespace()
    store = LearnerStore(path, namespace=ns)
    try:
        summary = store.namespace_summary(namespace=ns)
    finally:
        store.close()

    print(f"Namespace summary for {ns!r} in {path!r}:")
    print("  row counts:")
    for table, n in summary["row_counts"].items():
        print(f"    {table:18s}: {n}")
    snap = summary["latest_snapshot"]
    if snap is None:
        print("  latest snapshot   : (none)")
    else:
        print("  latest snapshot   :")
        print(f"    snapshot_id     : {snap.snapshot_id}")
        print(f"    llm_core        : {snap.llm_core}")
        print(f"    batch_index     : {snap.batch_index}")
        print(f"    known_good      : {bool(snap.known_good)}")
        print(f"    created_at      : {snap.created_at}")

    # Write tiers (Subtask 12): shadow rows by reason and memory_type,
    # and the probation lifecycle's tier counts.
    shadow = summary.get("shadow_counts") or {}
    if not shadow:
        print("  shadow memories   : (none)")
    else:
        print("  shadow memories   :")
        for reason, by_type in shadow.items():
            total = sum(by_type.values())
            print(f"    {reason:18s}: {total}")
            for memory_type, n in by_type.items():
                print(f"      {memory_type or '(no type)':16s}: {n}")
    tiers = summary.get("tier_counts") or {}
    if tiers:
        print("  tracked tiers     : "
              + ", ".join(f"{t}={n}" for t, n in tiers.items()))
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    path = _resolve_path(args.path)
    _require_file(path)
    ns = args.namespace
    if not ns:
        raise SystemExit("reset requires --namespace.")
    if not args.confirm:
        raise SystemExit(
            f"Refusing to reset namespace {ns!r} without --confirm. "
            "This permanently deletes ALL rows for that namespace "
            "across every table. Re-run with --confirm to proceed."
        )
    store = LearnerStore(path, namespace=ns)
    try:
        before = store.namespace_summary(namespace=ns)["row_counts"]
        store.reset_namespace(namespace=ns)
        after = store.namespace_summary(namespace=ns)["row_counts"]
    finally:
        store.close()
    total_before = sum(before.values())
    print(
        f"Reset namespace {ns!r}: removed {total_before} row(s) "
        f"across {len(before)} table(s)."
    )
    for table in before:
        print(f"    {table:18s}: {before[table]} -> {after[table]}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Inspect / reset the gate-learner sidecar store."
    )
    ap.add_argument(
        "--path",
        default=None,
        help="Store file path (default: memory.gate_learner."
        "sidecar_path from config.yaml).",
    )
    sub = ap.add_subparsers(dest="command", required=True)

    sub.add_parser("list", help="List all namespaces in the store.")

    p_sum = sub.add_parser(
        "summarize",
        help="Row counts per table + latest snapshot for a namespace.",
    )
    p_sum.add_argument(
        "--namespace", default=None,
        help="Namespace (default: memory.gate_learner.namespace).",
    )

    p_reset = sub.add_parser(
        "reset", help="Delete all rows for one namespace (--confirm)."
    )
    p_reset.add_argument("--namespace", required=True)
    p_reset.add_argument(
        "--confirm", action="store_true",
        help="Required to actually perform the destructive reset.",
    )

    args = ap.parse_args()
    if args.command == "list":
        return cmd_list(args)
    if args.command == "summarize":
        return cmd_summarize(args)
    if args.command == "reset":
        return cmd_reset(args)
    ap.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    sys.exit(main())

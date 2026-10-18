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
                               memory_type, tier counts, and the fast-loop
                               statistics (Subtask 14): top / bottom
                               memories by corrected usage, the fact-type
                               table, per-gate bin tables (bins with
                               n >= --min-n) and misses by category, for
                               one namespace (default from config).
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
    store = LearnerStore(path, namespace=ns)
    try:
        for line in fast_loop_report(store, ns, _fast_loop_config(),
                                     min_n=args.min_n, top=args.top):
            print(line)
        for line in batch_loop_report(store, ns):
            print(line)
    finally:
        store.close()
    return 0


def batch_loop_report(store, namespace) -> list:
    """The learner's settings trajectory per llm_core (Subtask 16):
    every change with its guardrail outcome, the current settings and
    the exploration share."""
    out = []
    cores = store.bl_cores(namespace=namespace)
    if not cores:
        out.append("  batch loop        : (no batches)")
        return out
    for core in cores:
        st = store.bl_state(core, namespace=namespace) or {}
        trials = store.bl_trials(core, namespace=namespace)
        n_exp = sum(1 for t in trials if t["explore"])
        out.append(f"  batch loop {core}: version {st.get('version')}, "
                   f"{st.get('batch_index')} batch(es), pending "
                   f"{(st.get('pending') or {}).get('id')}, exploration "
                   f"{n_exp}/{len(trials)} trials")
        outcome = {}
        for h in store.bl_history(core, namespace=namespace):
            if h["kind"] in ("accept", "rollback"):
                outcome[h["proposal_id"]] = h
        for h in store.bl_history(core, namespace=namespace):
            if h["kind"] != "change":
                continue
            o = outcome.get(h["proposal_id"])
            verdict = ("pending" if o is None else
                       "accepted (empty range)" if o["kind"] == "accept"
                       and o.get("guardrail") is None else
                       f"{o['kind']}ed" if o["kind"] == "accept" else
                       "rolled back")
            g = (o or {}).get("guardrail") or {}
            extra = (f" diff={g['diff']:+.3f} lb={g['lower_bound']:+.3f}"
                     if g else "")
            gate, _c, mt = h["parameter"]
            out.append(f"    clock {h['core_clock']:>5}: {gate}|{mt} "
                       f"{h['from_value']} -> {h['value']} "
                       f"({h['direction']}) {verdict}{extra}")
        vs = store.bl_version_settings(core, int(st.get("version", 0)),
                                       namespace=namespace) or {}
        out.append("    current: " + ", ".join(
            f"{k}={v}" for k, v in sorted(vs.items())))
    return out


def _fast_loop_config():
    from aios.memory.learner.fast_loop import FastLoopConfig

    try:
        from aios.config.config_manager import config as global_config

        mem = global_config.config.get("memory", {}) or {}
    except Exception:
        mem = {}
    return FastLoopConfig.from_config(mem)


def _iv(est) -> str:
    """'0.42 [0.31, 0.55]' or '-' when there is no evidence."""
    if est.p is None:
        return "-"
    return f"{est.p:.2f} [{est.lo:.2f}, {est.hi:.2f}]"


def fast_loop_report(store, namespace, cfg, min_n: int = 5,
                     top: int = 5, discounted: bool = False):
    """Lines of the fast-loop section of ``summarize`` (Subtask 14).

    Usage rates are corrected for labeler noise (FPR / FNR per memory
    type from ``cfg``); intervals are 90% credible intervals; ``n`` is
    the evidence behind each rate. Bin tables list bins with total
    count >= ``min_n``.
    """
    from aios.memory.learner.estimators import (
        bin_miss_rate, bin_usage, fact_type_usage, memory_usage,
        novelty_later_used,
    )
    from aios.memory.learner.store import FL_MICRO

    out = []
    trials = store.list_trial_stats(namespace=namespace)
    if not trials:
        out.append("  fast loop         : (no trials applied)")
        return out
    runs = sorted({t["run_id"] for t in trials})
    out.append(f"  fast loop         : {len(trials)} trial(s) in "
               f"{len(runs)} run(s): {', '.join(runs)}")
    if discounted:
        out.append("    (discounted counts)")

    # Memories by corrected usage.
    mems = []
    for row in store.list_fl_memories(namespace=namespace):
        est = memory_usage(row, cfg, discounted=discounted)
        if est.p is not None:
            mems.append((est, row))
    mems.sort(key=lambda x: (-x[0].p, -x[0].n, x[1]["memory_id"]))
    out.append(f"  memories by corrected usage ({len(mems)} with labels; "
               "rate [90% interval], n labels, observed rate):")
    hdr = (f"    {'memory':10s} {'type':12s} {'fact_type':20s} "
           f"{'n':>4s} {'obs':>5s}  corrected           misses")
    shown = mems[:top] + ([None] if len(mems) > 2 * top else []) + (
        mems[-top:] if len(mems) > top else [])
    if len(mems) <= 2 * top:
        shown = mems
    out.append(hdr)
    for item in shown:
        if item is None:
            out.append("    ...")
            continue
        est, row = item
        misses = ",".join(f"{k}={v}" for k, v in
                          sorted(row["fl_misses"].items())) or "-"
        out.append(
            f"    {row['memory_id'][:10]:10s} "
            f"{(row['memory_type'] or '?')[:12]:12s} "
            f"{(row['fact_type'] or '?')[:20]:20s} {est.n:4.0f} "
            f"{est.p_obs:5.2f}  {_iv(est):19s} {misses}")

    # Fact types.
    facts = store.list_fact_type_stats(namespace=namespace)
    facts = [f for f in facts if any(f.get(c) for c in (
        "admits", "rejects", "updates", "noops", "injected"))]
    if facts:
        out.append("  fact types (adm/rej/upd/noop, probation "
                   "adm/prom/exp, write-gate misses raw/weighted, "
                   "injected, used/unused, corrected usage):")
        for f in facts:
            est = fact_type_usage(f, cfg, discounted=discounted)
            out.append(
                f"    {f['llm_core'][:14]:14s} {f['fact_type'][:24]:24s} "
                f"{f['admits']}/{f['rejects']}/{f['updates']}/"
                f"{f['noops']}  p {f['probation_admits']}/"
                f"{f['probation_promotions']}/{f['probation_expiries']}  "
                f"wg {f['write_gate_misses']}/"
                f"{f['write_gate_misses_w'] / FL_MICRO:.2f}  "
                f"inj {f['injected']}  "
                f"{f['labeled_used']}/{f['labeled_unused']}  {_iv(est)}")

    def _n(row, cols):
        src = row["discounted"] if discounted else row
        return sum(float(src.get(c, 0) or 0) for c in cols)

    width = cfg.bin_width
    for gate, cols in (
        ("retrieval", ("kept_used", "kept_unused", "kept_not_injected",
                       "dropped")),
        ("novelty", ("admitted", "rejected")),
        ("redundancy", ("dropped",)),
    ):
        rows = [r for r in store.list_gate_bins(gate=gate,
                                                namespace=namespace)
                if _n(r, cols) >= min_n]
        if not rows:
            out.append(f"  {gate + ' bins':18s}: (none with n >= {min_n})")
            continue
        if gate == "retrieval":
            out.append(f"  retrieval bins (similarity; n >= {min_n}): "
                       "bin, kept used/unused/not-injected, dropped, "
                       "dropped-then-missed raw/weighted, corrected usage "
                       "of kept, weighted miss rate of dropped")
        elif gate == "novelty":
            out.append(f"  novelty bins (max_sim; n >= {min_n}): bin, "
                       "admitted, later used / never used, rejected, "
                       "rejected-then-missed raw/weighted, later-used "
                       "rate (uncorrected), weighted miss rate of rejected")
        else:
            out.append(f"  redundancy bins (pair cosine; n >= {min_n}): "
                       "bin, dropped, dropped-then-missed raw/weighted, "
                       "weighted miss rate")
        group = None
        for r in rows:
            if (r["llm_core"], r["memory_type"]) != group:
                group = (r["llm_core"], r["memory_type"])
                out.append(f"    [{group[0] or '?'} / "
                           f"{group[1] or '(no type)'}]")
            lo = r["bin"] * width
            label = f"{lo:.2f}-{lo + width:.2f}"
            miss = bin_miss_rate(r, discounted=discounted)
            if gate == "retrieval":
                use = bin_usage(r, cfg, discounted=discounted)
                out.append(
                    f"      {label}  {r['kept_used']}/{r['kept_unused']}/"
                    f"{r['kept_not_injected']}  drop {r['dropped']}  "
                    f"dtm {r['dropped_then_missed']}/"
                    f"{r['dropped_then_missed_w'] / FL_MICRO:.2f}  "
                    f"use {_iv(use)} (n {use.n:.0f})  "
                    f"miss {_iv(miss)}")
            elif gate == "novelty":
                later = novelty_later_used(r, discounted=discounted)
                out.append(
                    f"      {label}  adm {r['admitted']}  "
                    f"{r['admitted_later_used']}/{r['admitted_never_used']}"
                    f"  rej {r['rejected']}  rtm "
                    f"{r['rejected_then_missed']}/"
                    f"{r['rejected_then_missed_w'] / FL_MICRO:.2f}  "
                    f"later-used {_iv(later)}  miss {_iv(miss)}")
            else:
                out.append(
                    f"      {label}  drop {r['dropped']}  dtm "
                    f"{r['dropped_then_missed']}/"
                    f"{r['dropped_then_missed_w'] / FL_MICRO:.2f}  "
                    f"miss {_iv(miss)}")

    # Misses by attribution and by fact category, raw vs weighted.
    raw, wtd = {}, {}
    for t in trials:
        for k, v in t["misses"].items():
            raw[k] = raw.get(k, 0) + v
        for k, v in t["misses_w"].items():
            wtd[k] = wtd.get(k, 0) + v
    if raw:
        for prefix, title in (("attr:", "by attribution"),
                              ("fact:", "by fact category")):
            keys = sorted(k for k in raw if k.startswith(prefix))
            out.append(f"  misses {title} (raw / weighted): " + ", ".join(
                f"{k[len(prefix):]} {raw[k]}/{wtd.get(k, 0) / FL_MICRO:.2f}"
                for k in keys))
    else:
        out.append("  misses            : (none)")
    return out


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
    p_sum.add_argument(
        "--min-n", type=int, default=5,
        help="Fast-loop bin tables list bins with n >= this (default 5).",
    )
    p_sum.add_argument(
        "--top", type=int, default=5,
        help="Top / bottom memories by corrected usage (default 5).",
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

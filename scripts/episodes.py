#!/usr/bin/env python3
"""Fold a run's episode event log into one summary row per trial (Subtask 8).

Reads an append-only, event-sourced episode log
(``logs/episodes/<run_id>.jsonl`` — see ``aios/memory/learner/episodes.py``)
and reconstructs a per-trial summary: because events for a trial arrive
at different times (the write, retrieval, injection, response, reward,
and store_count events are emitted from different code paths), the log is
NOT one-record-per-trial; this tool folds the event stream back into one
row per ``trial_id``.

Per-trial summary columns:
  * trial            — the trial_id
  * mem_written      — memories written this trial (the store_count DELTA
                       vs. the previous trial's store_count for the same
                       user; the first trial's delta is its store_count)
  * injected         — count of injected memories (from the injection event)
  * used             — injected memories the usage labeler marked used
                       (from the usage event; ``-`` when no usage event)
  * use_ratio        — used / injected (the memories-used ratio per trial)
  * block_tokens     — injected memory-block tokens (fixed tokenizer)
  * extract_tokens   — native extraction PRIMARY tokens (fixed tokenizer of
                       the full extraction prompt), summed across writes
  * provider_tokens  — provider-reported prompt+completion tokens for the
                       response (secondary metric)
  * reward           — the trial reward value
  * response         — whether a response event was recorded (yes/no)

When the run used the probation tier (Subtask 12) a "Write tiers" section
lists, per trial, the writes sent to probation and the memories promoted
and expired (from the ``tier`` events).

USAGE:
    python scripts/episodes.py logs/episodes/<run_id>.jsonl
    python scripts/episodes.py --run-id <run_id>          # resolves dir from config
    python scripts/episodes.py <path> --json              # machine-readable
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import OrderedDict, defaultdict
from typing import Any, Dict, List, Optional


def _resolve_path(path: Optional[str], run_id: Optional[str]) -> str:
    if path:
        return path
    if not run_id:
        raise SystemExit("provide a log path or --run-id")
    # Resolve dir from config (default logs/episodes).
    directory = "logs/episodes"
    try:
        _here = os.path.dirname(os.path.abspath(__file__))
        _root = os.path.abspath(os.path.join(_here, ".."))
        if _root not in sys.path:
            sys.path.insert(0, _root)
        from aios.config.config_manager import config as global_config

        mem = global_config.config.get("memory", {}) or {}
        directory = (mem.get("episode_log", {}) or {}).get(
            "dir", "logs/episodes"
        )
    except Exception:
        pass
    return os.path.join(directory, f"{run_id}.jsonl")


def _load_events(path: str) -> List[Dict[str, Any]]:
    events: List[Dict[str, Any]] = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                # Skip a malformed line rather than abort the fold.
                continue
    return events


def fold_run(
    events: List[Dict[str, Any]], attribute_offline: bool = False,
    derive_values: bool = True,
) -> "OrderedDict[str, dict]":
    """Fold an event list into ``{trial_id: summary_row}`` in first-seen
    trial order.

    ``mem_written`` is the store_count delta: each trial's raw
    store_count minus the running previous store_count seen for the same
    ``user_id`` (so a shared user across trials yields per-trial deltas,
    not cumulative totals). Trials with no store_count event report
    ``None``.

    ``miss_counts`` (Subtask 11) is a per-category count of attributed
    missing facts for the trial. By default it is folded from the recorded
    ``miss`` events (emitted online by the attribution subscriber). When
    ``attribute_offline`` is True, the SAME ``attribute_misses`` function
    is instead re-run here from the trial's events + the reward's
    ``missing_facts`` + the user's prior writes — so a log that has
    ``missing_facts`` but no ``miss`` events (offline-only fold) still gets
    a category breakdown.
    """
    trials: "OrderedDict[str, dict]" = OrderedDict()

    def _row(trial_id: str) -> dict:
        if trial_id not in trials:
            trials[trial_id] = {
                "trial": trial_id,
                "user_id": None,
                "mem_written": None,
                "store_count": None,
                "injected": 0,
                "used": None,
                "block_tokens": 0,
                "extract_tokens": 0,
                "provider_tokens": 0,
                "reward": None,
                "response": False,
                "n_missing": 0,
                "miss_counts": {},
                # Subtask 12: probation writes + tier transitions.
                "probation_writes": 0,
                "promoted": 0,
                "expired": 0,
                # Subtask 13: write decisions (admit = a new memory).
                "admits": 0,
                "rejects": 0,
                "updates": 0,
                "noops": 0,
            }
        return trials[trial_id]

    for ev in events:
        etype = ev.get("event")
        tid = ev.get("trial_id")
        if tid is None:
            # Events without a trial_id can't be attributed to a trial
            # row; skip (they still exist in the raw log).
            continue
        row = _row(str(tid))
        if ev.get("user_id") and row["user_id"] is None:
            row["user_id"] = ev.get("user_id")

        if etype == "write":
            xt = ev.get("extraction_tokens") or {}
            row["extract_tokens"] += int(
                xt.get("prompt_logical_tokens", 0) or 0
            )
            if ev.get("tier") == "probation" and (
                    ev.get("decision") == "admit"):
                row["probation_writes"] += 1
            _dkey = _DECISION_KEYS.get(ev.get("decision"))
            if _dkey:
                row[_dkey] += 1
        elif etype == "tier":
            # Subtask 12: per-trial promote / expire counts.
            if ev.get("action") == "promote":
                row["promoted"] += 1
            elif ev.get("action") == "expire":
                row["expired"] += 1
        elif etype == "injection":
            row["injected"] = len(ev.get("injected") or [])
            row["block_tokens"] = int(ev.get("memory_block_tokens", 0) or 0)
        elif etype == "response":
            row["response"] = True
            pt = ev.get("provider_prompt_tokens") or 0
            ct = ev.get("provider_completion_tokens") or 0
            row["provider_tokens"] = int(pt) + int(ct)
        elif etype == "reward":
            row["reward"] = ev.get("reward_value")
            # Subtask 11: how many missing facts the judge reported for
            # this trial (the denominator the invariant checker uses).
            row["n_missing"] = len(ev.get("missing_facts") or [])
        elif etype == "store_count":
            row["store_count"] = int(ev.get("stored_count", 0) or 0)
        elif etype == "usage":
            # Count injected memories the labeler marked used (Subtask 9).
            row["used"] = sum(
                1 for lb in (ev.get("labels") or [])
                if isinstance(lb, dict) and lb.get("used")
            )
        elif etype == "miss":
            # Subtask 11: per-category attributed-miss counts, folded from
            # the online attribution subscriber's miss events.
            cat = ev.get("attribution") or "unknown"
            row["miss_counts"][cat] = row["miss_counts"].get(cat, 0) + 1

    # Compute mem_written as the per-user store_count delta in trial
    # order (the memories-written metric).
    prev_by_user: Dict[str, int] = {}
    for row in trials.values():
        sc = row["store_count"]
        if sc is None:
            continue
        uid = row["user_id"] or "<none>"
        prev = prev_by_user.get(uid, 0)
        row["mem_written"] = sc - prev
        prev_by_user[uid] = sc

    if attribute_offline:
        _attribute_offline(events, trials, derive_values=derive_values)

    return trials


def _attribute_offline(
    events: List[Dict[str, Any]], trials: "OrderedDict[str, dict]",
    derive_values: bool = True,
) -> None:
    """Re-run ``attribute_misses`` from the raw events (offline parity
    with the online subscriber), OVERWRITING each trial's ``miss_counts``.

    Groups events by (user_id, trial_id), accumulates per-user prior
    writes in trial order, and attributes each reward's ``missing_facts``.
    Uses the same pure function the online subscriber uses — the ONLY
    difference is where the events come from (a saved log vs. the live
    stream).

    ``derive_values=False`` disables the template-based value recovery
    (sentence-only matching — the pre-value-matching behavior, kept for
    before/after comparison). Each attributed trial row also gets
    ``miss_attributions`` (the ``MissAttribution`` objects).
    """
    try:
        _here = os.path.dirname(os.path.abspath(__file__))
        _root = os.path.abspath(os.path.join(_here, ".."))
        if _root not in sys.path:
            sys.path.insert(0, _root)
        from aios.memory.learner.attribution import (
            attribute_misses, derive_fact_value,
        )
    except Exception as e:  # attribution unavailable → leave online counts
        print(f"(offline attribution unavailable: {e})", file=sys.stderr)
        return

    # Per-trial event buckets (trial-scoped events) + per-user prior writes.
    trial_scoped = {"write", "retrieval", "injection", "response", "usage"}
    by_trial: Dict[str, List[dict]] = {}
    reward_by_trial: Dict[str, dict] = {}
    tier_by_trial: Dict[str, List[dict]] = {}
    for ev in events:
        tid = ev.get("trial_id")
        if tid is None:
            continue
        tid = str(tid)
        etype = ev.get("event")
        if etype in trial_scoped:
            by_trial.setdefault(tid, []).append(ev)
        elif etype == "tier":
            tier_by_trial.setdefault(tid, []).append(ev)
        elif etype == "reward":
            reward_by_trial[tid] = ev

    # Accumulate prior writes per user as we walk trials in first-seen order.
    user_writes: Dict[str, List[dict]] = {}
    for tid, row in trials.items():
        reward = reward_by_trial.get(tid)
        trial_events = by_trial.get(tid, [])
        uid = row.get("user_id") or "<none>"
        this_write_ids = {id(e) for e in trial_events
                          if e.get("event") == "write"}
        prior = [e for e in user_writes.get(uid, [])
                 if id(e) not in this_write_ids]
        missing = (reward.get("missing_facts") if reward else None) or []
        if missing:
            # Logs written before the payload carried ``value`` (the saved
            # s11 runs): recover it from the fact text via the category's
            # template so value matching applies to them too.
            if derive_values:
                missing = [
                    f if f.get("value") else {
                        **f, "value": derive_fact_value(
                            f.get("text"), f.get("category"))}
                    for f in missing
                ]
            atts = attribute_misses(
                trial_events=trial_events,
                prior_write_events=prior,
                missing_facts=missing,
            )
            counts: Dict[str, int] = {}
            for a in atts:
                counts[a.attribution] = counts.get(a.attribution, 0) + 1
            row["miss_counts"] = counts
            row["miss_attributions"] = atts
        # Register this trial's writes into the user's prior-write pool.
        user_writes.setdefault(uid, []).extend(
            e for e in trial_events if e.get("event") == "write")
        # ... and its tier events (probation expiries change what counts
        # as stored for later trials).
        user_writes[uid].extend(tier_by_trial.get(tid, []))


def _print_summary(run_id: str, trials: "OrderedDict[str, dict]") -> None:
    print(f"Episode summary for run {run_id!r} ({len(trials)} trial(s)):")
    header = (
        f"  {'trial':<10} {'mem_wr':>6} {'inj':>4} {'used':>4} "
        f"{'use_ratio':>9} {'block_tok':>9} "
        f"{'extract_tok':>11} {'prov_tok':>8} {'reward':>7} {'resp':>4}"
    )
    print(header)
    print("  " + "-" * (len(header) - 2))
    for row in trials.values():
        used = row.get("used")
        inj = row["injected"]
        if used is None:
            ratio = "-"
        elif inj:
            ratio = f"{used / inj:.2f}"
        else:
            ratio = "0.00"
        print(
            f"  {str(row['trial']):<10} "
            f"{_fmt(row['mem_written']):>6} "
            f"{row['injected']:>4} "
            f"{_fmt(used):>4} "
            f"{ratio:>9} "
            f"{row['block_tokens']:>9} "
            f"{row['extract_tokens']:>11} "
            f"{row['provider_tokens']:>8} "
            f"{_fmt(row['reward']):>7} "
            f"{'yes' if row['response'] else 'no':>4}"
        )

    # Subtask 11: per-trial miss attribution breakdown + run totals.
    any_miss = any(r.get("miss_counts") or r.get("n_missing")
                   for r in trials.values())
    if any_miss:
        print("\n  Miss attribution (per trial):")
        totals: "OrderedDict[str, int]" = OrderedDict()
        for row in trials.values():
            mc = row.get("miss_counts") or {}
            n_missing = row.get("n_missing", 0)
            if not mc and not n_missing:
                continue
            parts = ", ".join(f"{k}={v}" for k, v in sorted(mc.items()))
            print(f"    trial {str(row['trial']):<8} "
                  f"missing={n_missing}  attributed[{parts or '-'}]")
            for k, v in mc.items():
                totals[k] = totals.get(k, 0) + v
        if totals:
            print("  Miss attribution (run totals): "
                  + ", ".join(f"{k}={v}" for k, v in sorted(totals.items())))


# write-event decision -> per-trial counter (Subtask 13).
_DECISION_KEYS = {"admit": "admits", "reject": "rejects",
                  "update": "updates", "noop": "noops"}


def _print_write_decisions(trials: "OrderedDict[str, dict]") -> None:
    """Subtask 13: per-trial write decisions. Printed only when the run
    has an update or a no-op (older logs have neither)."""
    keys = ("admits", "rejects", "updates", "noops")
    if not any(r.get(k) for r in trials.values()
               for k in ("updates", "noops")):
        return
    print("\n  Write decisions (per trial):")
    totals = {k: 0 for k in keys}
    for row in trials.values():
        print(f"    trial {str(row['trial']):<8} "
              + "  ".join(f"{k}={row.get(k, 0)}" for k in keys))
        for k in keys:
            totals[k] += row.get(k, 0)
    print("  Write decisions (run totals): "
          + ", ".join(f"{k}={v}" for k, v in totals.items()))


def _print_tiers(trials: "OrderedDict[str, dict]") -> None:
    """Subtask 12: per-trial probation writes, promotions, expiries."""
    keys = ("probation_writes", "promoted", "expired")
    if not any(r.get(k) for r in trials.values() for k in keys):
        return
    print("\n  Write tiers (per trial):")
    totals = {k: 0 for k in keys}
    for row in trials.values():
        if not any(row.get(k) for k in keys):
            continue
        print(f"    trial {str(row['trial']):<8} "
              f"probation_writes={row['probation_writes']}  "
              f"promoted={row['promoted']}  expired={row['expired']}")
        for k in keys:
            totals[k] += row[k]
    print("  Write tiers (run totals): "
          + ", ".join(f"{k}={v}" for k, v in totals.items()))


def batch_lines(events: List[Dict[str, Any]]) -> List[str]:
    """The learner's batch loop in a run (Subtask 16): one line per
    batch (status, applied change, guardrail verdict) and the
    exploration share per llm_core."""
    out: List[str] = []
    batches = [e for e in events if e.get("event") == "batch"]
    explores = [e for e in events if e.get("event") == "explore"]
    if not batches and not explores:
        return out
    out.append("\n  Batch loop:")
    for e in batches:
        line = (f"    {e.get('llm_core')} batch {e.get('batch_index')} "
                f"@clock {e.get('core_clock')}: {e.get('status')}")
        g = e.get("guardrail")
        if g:
            verdict = "ACCEPT" if g.get("accept") else "ROLLBACK"
            line += (f"; guardrail {verdict} {g.get('proposal_id')} "
                     f"diff={g.get('diff'):+.3f} "
                     f"lb={g.get('lower_bound'):+.3f}")
        for prop in e.get("proposals") or []:
            if prop.get("selected"):
                par = prop["parameter"]
                line += (f"; applied {par['gate']}|{par['memory_type']} "
                         f"{prop['old_value']} -> {prop['new_value']}")
        out.append(line)
    trials: Dict[str, set] = defaultdict(set)
    for e in events:
        if e.get("event") == "reward":
            trials[e.get("llm_core") or ""].add(str(e.get("trial_id")))
    for core, ids in sorted(trials.items()):
        n_exp = len({str(e.get("trial_id")) for e in explores
                     if (e.get("llm_core") or "") == core})
        out.append(f"    exploration {core}: {n_exp}/{len(ids)} trials")
    return out


def _fmt(v: Any) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def main() -> int:
    ap = argparse.ArgumentParser(
        description="Fold a run's episode log into per-trial rows."
    )
    ap.add_argument(
        "path", nargs="?", default=None,
        help="Path to logs/episodes/<run_id>.jsonl (or use --run-id).",
    )
    ap.add_argument(
        "--run-id", default=None,
        help="Run id; resolves the log path from config's episode_log.dir.",
    )
    ap.add_argument(
        "--json", action="store_true",
        help="Emit the folded rows as JSON instead of a table.",
    )
    ap.add_argument(
        "--attribute-offline", action="store_true",
        help=(
            "Re-run miss attribution offline from the raw events (Subtask "
            "11) instead of folding the recorded miss events. Useful for a "
            "log that has reward.missing_facts but no miss events."
        ),
    )
    ap.add_argument(
        "--no-value-match", action="store_true",
        help=(
            "With --attribute-offline: do not recover fact values from the "
            "fact text, i.e. match on the sentence only (the behavior "
            "before value matching; for before/after comparison)."
        ),
    )
    args = ap.parse_args()

    path = _resolve_path(args.path, args.run_id)
    if not os.path.exists(path):
        raise SystemExit(f"episode log not found: {path}")

    run_id = os.path.splitext(os.path.basename(path))[0]
    events = _load_events(path)
    trials = fold_run(events, attribute_offline=args.attribute_offline,
                      derive_values=not args.no_value_match)

    if args.json:
        rows = [{k: v for k, v in r.items() if k != "miss_attributions"}
                for r in trials.values()]
        print(json.dumps(rows, indent=2, default=str))
    else:
        _print_summary(run_id, trials)
        _print_tiers(trials)
        _print_write_decisions(trials)
        for line in batch_lines(events):
            print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())

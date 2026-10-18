#!/usr/bin/env python3
"""Headroom analysis of the pm_v1 condition runs (Subtask 16, Step 2).

Reads the runs written by ``scripts/headroom_runs.py`` (the ``done_*``
markers under ``logs/headroom/<tag>/``): each run's harness results
(per-trial judge scores) and its episode log. Per model it reports:

* mean judge score per condition, and each condition's PAIRED per-trial
  difference from A (same users, same interactions: paired by
  ``trial_index``) with a 95% bootstrap interval;
* the score distribution (share of trials at 5.0);
* injected memory-block tokens per trial (``memory_block_tokens``) and
  the injected memories' tokens split by memory type (fixed tokenizer,
  ``count_tokens`` of each injected text);
* written tokens per trial (``content_tokens`` of admitted writes and
  updates), split by memory type;
* mean score by interaction index;
* wall-clock per trial: the gap between consecutive ``reward`` events
  of a run (the harness runs trials one after another, so it covers the
  profile / task agents' writes, the assistant call and the judge); the
  first trial (kernel warm-up) is left out.

    python scripts/headroom_report.py --tag s16 [--json out.json]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics as st
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

CONDITIONS = ("A", "B", "C", "D")
LABELS = {"A": "gates off", "B": "profile + task only",
          "C": "B + no conversation writes", "D": "no memory injected"}
TYPES = ("profile", "task_context", "conversation")


def trial_scores(results_json: str) -> Dict[int, Dict[str, Any]]:
    """``{trial_index: {score, interaction}}`` (mean of the three judge
    scores; failed or unscored trials left out)."""
    with open(results_json, encoding="utf-8") as fh:
        data = json.load(fh)
    out = {}
    for cond in data.get("conditions", []):
        for t in cond.get("trials", []):
            vals = [t.get(k) for k in ("profile_usage_score",
                                       "task_usage_score",
                                       "integration_score")]
            if t.get("failed") or any(v is None for v in vals):
                continue
            out[int(t["trial_index"])] = {
                "score": sum(vals) / 3.0,
                "interaction": t.get("interaction_index")}
    return out


def episode_tokens(events: List[Dict[str, Any]]) -> Dict[int, Dict]:
    """Per trial: block tokens, injected tokens by type, written tokens
    by type."""
    from aios.memory.learner.episodes import count_tokens

    mtype: Dict[str, str] = {}
    for e in events:
        if e.get("event") == "write" and e.get("memory_id"):
            mtype[e["memory_id"]] = e.get("memory_type") or ""
        if e.get("event") == "retrieval":
            for c in e.get("candidates") or []:
                if c.get("id") and c.get("memory_type"):
                    mtype.setdefault(c["id"], c["memory_type"])
    per: Dict[int, Dict] = defaultdict(lambda: {
        "block": 0, "injected": defaultdict(int), "n_injected":
        defaultdict(int), "written": defaultdict(int)})
    for e in events:
        tid = e.get("trial_id")
        if tid is None:
            continue
        row = per[int(tid)]
        if e.get("event") == "injection":
            row["block"] += int(e.get("memory_block_tokens") or 0)
            for item in e.get("injected") or []:
                t = mtype.get(item.get("id"), "")
                row["injected"][t] += count_tokens(item.get("text") or "")
                row["n_injected"][t] += 1
        elif e.get("event") == "write" and e.get("decision") in (
                "admit", "update"):
            row["written"][e.get("memory_type") or ""] += int(
                e.get("content_tokens") or 0)
    return per


def trial_seconds(events: List[Dict[str, Any]]) -> List[float]:
    """Seconds between consecutive reward events (first trial left
    out)."""
    ts = sorted(float(e["ts"]) for e in events
                if e.get("event") == "reward" and e.get("ts") is not None)
    return [b - a for a, b in zip(ts, ts[1:])]


def _p90(values: List[float]) -> Optional[float]:
    if not values:
        return None
    v = sorted(values)
    return v[min(len(v) - 1, int(round(0.9 * (len(v) - 1))))]


def paired_ci(a: Dict[int, float], b: Dict[int, float],
              samples: int = 10000, seed: int = 0) -> Dict[str, Any]:
    """Mean of ``b - a`` over shared trials, 95% bootstrap interval."""
    import numpy as np

    keys = sorted(set(a) & set(b))
    if not keys:
        return {"n": 0, "mean": None, "lo": None, "hi": None}
    d = np.array([b[k] - a[k] for k in keys])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(d), size=(samples, len(d)))
    means = d[idx].mean(axis=1)
    return {"n": len(keys), "mean": float(d.mean()),
            "lo": float(np.quantile(means, 0.025)),
            "hi": float(np.quantile(means, 0.975))}


def load_runs(tag: str) -> Dict[str, Dict[str, Dict]]:
    art = os.path.join(_ROOT, "logs", "headroom", tag)
    runs: Dict[str, Dict[str, Dict]] = defaultdict(dict)
    for marker in sorted(glob.glob(os.path.join(art, "done_*.json"))):
        with open(marker) as fh:
            m = json.load(fh)
        res = glob.glob(os.path.join(m["results_dir"], "results_*.json"))
        if not res:
            continue
        from aios.memory.learner.fast_loop import read_episode_log
        events = read_episode_log(m["episode_log"])
        runs[m["model"]][m["condition"]] = {
            "scores": trial_scores(res[0]),
            "tokens": episode_tokens(events),
            "seconds": trial_seconds(events),
            "run_id": m["run_id"]}
    return runs


def model_report(conds: Dict[str, Dict]) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    base = {k: v["score"] for k, v in conds.get("A", {}).get(
        "scores", {}).items()}
    for c in CONDITIONS:
        if c not in conds:
            continue
        sc = conds[c]["scores"]
        vals = [v["score"] for v in sc.values()]
        tok = conds[c]["tokens"]
        n = len(tok) or 1
        inj = {t: sum(r["injected"].get(t, 0) for r in tok.values()) / n
               for t in TYPES}
        ninj = {t: sum(r["n_injected"].get(t, 0) for r in tok.values()) / n
                for t in TYPES}
        wr = {t: sum(r["written"].get(t, 0) for r in tok.values()) / n
              for t in TYPES}
        by_inter: Dict[int, List[float]] = defaultdict(list)
        for v in sc.values():
            if v["interaction"] is not None:
                by_inter[int(v["interaction"])].append(v["score"])
        out[c] = {
            "label": LABELS[c], "n": len(vals),
            "mean": st.mean(vals) if vals else None,
            "share_5": (sum(1 for v in vals if v >= 5.0 - 1e-9) / len(vals)
                        if vals else None),
            "diff_vs_A": (paired_ci(base, {k: v["score"]
                                           for k, v in sc.items()})
                          if c != "A" else None),
            "block_tokens": sum(r["block"] for r in tok.values()) / n,
            "injected_tokens_by_type": inj,
            "injected_count_by_type": ninj,
            "written_tokens_by_type": wr,
            "written_tokens": sum(wr.values()),
            "by_interaction": {i: st.mean(v)
                               for i, v in sorted(by_inter.items())},
            "seconds_mean": (st.mean(conds[c]["seconds"])
                             if conds[c]["seconds"] else None),
            "seconds_p90": _p90(conds[c]["seconds"]),
        }
    return out


def format_markdown(report: Dict[str, Dict]) -> str:
    lines = []
    for model, conds in report.items():
        lines.append(f"### {model}\n")
        lines.append("| Condition | n | Mean score | Diff vs A (95% CI) | "
                     "At 5.0 | Block tokens | Injected tokens P / T / C | "
                     "Written tokens | s / trial (mean, p90) |")
        lines.append("|---|---|---|---|---|---|---|---|---|")
        for c, r in conds.items():
            d = r["diff_vs_A"]
            diff = ("—" if d is None or d["mean"] is None else
                    f"{d['mean']:+.3f} [{d['lo']:+.3f}, {d['hi']:+.3f}]")
            it = r["injected_tokens_by_type"]
            lines.append(
                f"| {c}: {r['label']} | {r['n']} | {r['mean']:.3f} | "
                f"{diff} | {r['share_5']:.0%} | {r['block_tokens']:.0f} | "
                f"{it['profile']:.0f} / {it['task_context']:.0f} / "
                f"{it['conversation']:.0f} | {r['written_tokens']:.0f} | "
                f"{r['seconds_mean']:.0f}, {r['seconds_p90']:.0f} |")
        inter = sorted({i for r in conds.values()
                        for i in r["by_interaction"]})
        lines.append("\nMean score by interaction index:\n")
        lines.append("| Condition | " + " | ".join(str(i) for i in inter)
                     + " |")
        lines.append("|---|" + "---|" * len(inter))
        for c, r in conds.items():
            lines.append(f"| {c} | " + " | ".join(
                f"{r['by_interaction'].get(i, float('nan')):.2f}"
                for i in inter) + " |")
        lines.append("")
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--json", default=None)
    args = ap.parse_args(argv)
    runs = load_runs(args.tag)
    report = {model: model_report(conds) for model, conds in runs.items()}
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(report, fh, indent=2)
    print(format_markdown(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())

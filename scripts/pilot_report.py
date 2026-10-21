#!/usr/bin/env python3
"""Batch-loop milestone pilot report (Subtask 16, Step 6).

Reads the runs of ``scripts/pilot_runs.py`` (``logs/pilot/<tag>/``) and
reports, per condition and learner pass: mean judge score, share of
trials at 5.0, injected block tokens (by memory type) and written tokens
per trial; paired differences of L3 against A, T and C (per trial, same
user and interaction, 95% bootstrap, 10,000 resamples); the learner's
settings trajectory (every batch decision, guardrail result and
rollback; free moves listed separately); exploration share; the learning
curve by trial index across the passes; and a verdict on each
criterion pre-registered in docs/BATCH_LOOP.md ("Milestone pilot").

    python scripts/pilot_report.py --tag s16pilot --model gpt-4o \\
        [--json out.json] [--markdown out.md]
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import statistics as st
import sys
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scripts.headroom_report import (  # noqa: E402
    TYPES, episode_tokens, paired_ci, trial_scores, trial_seconds,
)

RUNS = ("A", "T", "C", "L1", "L2", "L3")
MARGIN = 0.25
BLOCK = 20


def summarize_run(scores: Dict[int, Dict], tokens: Dict[int, Dict],
                  seconds: List[float]) -> Dict[str, Any]:
    vals = [v["score"] for v in scores.values()]
    n = len(tokens) or 1
    return {
        "n": len(vals),
        "mean": st.mean(vals) if vals else None,
        "share_5": (sum(v >= 5.0 - 1e-9 for v in vals) / len(vals)
                    if vals else None),
        "block_tokens": sum(r["block"] for r in tokens.values()) / n,
        "injected_tokens_by_type": {
            t: sum(r["injected"].get(t, 0) for r in tokens.values()) / n
            for t in TYPES},
        "written_tokens": sum(sum(r["written"].values())
                              for r in tokens.values()) / n,
        "written_tokens_by_type": {
            t: sum(r["written"].get(t, 0) for r in tokens.values()) / n
            for t in TYPES},
        "seconds_mean": st.mean(seconds) if seconds else None,
    }


def learning_curve(score_maps: Dict[str, Dict[int, Dict]],
                   block: int = BLOCK) -> Dict[str, List[float]]:
    """Mean score per block of ``block`` trial indices, per run."""
    out = {}
    for run, sc in score_maps.items():
        top = max(sc) + 1 if sc else 0
        out[run] = [
            st.mean(v["score"] for k, v in sc.items()
                    if b <= k < b + block)
            for b in range(0, top, block)
            if any(b <= k < b + block for k in sc)]
    return out


def settings_trajectory(sidecar: str, model: str) -> Dict[str, Any]:
    """Every change with its outcome, from the learner's sidecar."""
    from aios.memory.learner.store import LearnerStore

    store = LearnerStore(sidecar)
    try:
        hist = store.bl_history(model)
        st_ = store.bl_state(model) or {}
        trials = store.bl_trials(model)
        final = store.bl_version_settings(model, int(st_.get("version", 0)))
        init = next((h["settings"] for h in hist if h["kind"] == "init"),
                    None)
    finally:
        store.close()
    outcome = {h["proposal_id"]: h for h in hist
               if h["kind"] in ("accept", "rollback")}
    guarded, free = [], []
    for h in hist:
        if h["kind"] != "change":
            continue
        o = outcome.get(h["proposal_id"])
        row = {"proposal_id": h["proposal_id"],
               "core_clock": h["core_clock"],
               "parameter": f"{h['parameter'][0]}|{h['parameter'][2]}",
               "from": h["from_value"], "to": h["value"],
               "direction": h["direction"],
               "evidence": h.get("evidence"),
               "outcome": (None if o is None else
                           "accepted" if o["kind"] == "accept"
                           else "rolled back early"
                           if (o.get("guardrail") or {}).get("early")
                           else "rolled back"),
               "guardrail": (o or {}).get("guardrail")}
        if (h.get("evidence") or {}).get("empty"):
            free.append(row)
        else:
            guarded.append(row)
    n_exp = sum(1 for t in trials if t["explore"])
    return {"initial": init, "final": final, "guarded_changes": guarded,
            "free_moves": free, "pending": (st_.get("pending") or {}).get(
                "id"),
            "batches": st_.get("batch_index"),
            "explore_trials": n_exp, "trials": len(trials),
            "explore_share": n_exp / len(trials) if trials else None}


def verdicts(runs: Dict[str, Dict], scores: Dict[str, Dict[int, float]],
             traj: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The pre-registered criteria, evaluated exactly as written."""
    out: Dict[str, Any] = {}
    if "L3" in scores and "T" in scores:
        d = paired_ci(scores["T"], scores["L3"])
        out["must_1_noninferior_to_T"] = {
            "diff": d, "pass": d["lo"] is not None and d["lo"] >= -MARGIN}
        lt, tt = runs["L3"]["block_tokens"], runs["T"]["block_tokens"]
        out["must_2_fewer_block_tokens_than_T"] = {
            "L3": lt, "T": tt, "pass": lt < tt}
    if "L3" in scores and "C" in scores:
        d = paired_ci(scores["C"], scores["L3"])
        out["target_1_within_margin_of_C"] = {
            "diff": d, "pass": d["lo"] is not None and d["lo"] >= -MARGIN}
    if traj and traj.get("initial") and traj.get("final"):
        i, f = traj["initial"], traj["final"]
        sim = f["similarity|conversation"] > i["similarity|conversation"]
        nov = f["novelty|conversation"] < i["novelty|conversation"]
        out["target_2_conversation_tightened"] = {
            "similarity": [i["similarity|conversation"],
                           f["similarity|conversation"]],
            "novelty": [i["novelty|conversation"],
                        f["novelty|conversation"]],
            "pass": sim or nov}
    for group in ("must", "target"):
        keys = [k for k in out if k.startswith(group)]
        out[group] = (all(out[k]["pass"] for k in keys)
                      if len(keys) == 2 else None)
    return out


def load(tag: str, model: str,
         baseline_tag: Optional[str] = None) -> Dict[str, Any]:
    """Runs of ``tag``; A / T / C from ``baseline_tag`` when given (the
    second pilot reuses the first pilot's baselines)."""
    from aios.memory.learner.fast_loop import read_episode_log

    slug = model.replace(":", "-").replace(".", "")
    runs, score_maps, sidecar = {}, {}, None
    for run in RUNS:
        t = baseline_tag if (baseline_tag and not run.startswith("L")) \
            else tag
        art = os.path.join(_ROOT, "logs", "pilot", t)
        marker = os.path.join(art, f"done_{slug}_{run}.json")
        if not os.path.exists(marker):
            continue
        m = json.load(open(marker))
        res = glob.glob(os.path.join(m["results_dir"], "results_*.json"))
        if not res:
            continue
        events = read_episode_log(m["episode_log"])
        sc = trial_scores(res[0])
        score_maps[run] = sc
        runs[run] = summarize_run(sc, episode_tokens(events),
                                  trial_seconds(events))
        if run.startswith("L"):
            sidecar = m["sidecar"]
    return {"runs": runs, "score_maps": score_maps, "sidecar": sidecar}


def build_report(tag: str, model: str,
                 baseline_tag: Optional[str] = None) -> Dict[str, Any]:
    data = load(tag, model, baseline_tag)
    runs, score_maps = data["runs"], data["score_maps"]
    flat = {r: {k: v["score"] for k, v in sc.items()}
            for r, sc in score_maps.items()}
    diffs = {}
    for ref in ("A", "T", "C"):
        if "L3" in flat and ref in flat:
            diffs[f"L3-{ref}"] = paired_ci(flat[ref], flat["L3"])
    for p in ("L1", "L2"):
        if p in flat and "T" in flat:
            diffs[f"{p}-T"] = paired_ci(flat["T"], flat[p])
    traj = (settings_trajectory(data["sidecar"], model)
            if data["sidecar"] else None)
    return {"model": model, "runs": runs, "paired": diffs,
            "learning_curve": learning_curve(score_maps),
            "trajectory": traj,
            "verdicts": verdicts(runs, flat, traj)}


def _ci(d):
    if not d or d.get("mean") is None:
        return "—"
    return f"{d['mean']:+.3f} [{d['lo']:+.3f}, {d['hi']:+.3f}] (n={d['n']})"


def format_markdown(rep: Dict[str, Any]) -> str:
    L = [f"### {rep['model']}\n",
         "| Run | n | Mean score | At 5.0 | Block tokens | Injected P / T / C"
         " | Written tokens | s / trial |", "|---|---|---|---|---|---|---|---|"]
    for run, r in rep["runs"].items():
        it = r["injected_tokens_by_type"]
        L.append(f"| {run} | {r['n']} | {r['mean']:.3f} | "
                 f"{r['share_5']:.0%} | {r['block_tokens']:.0f} | "
                 f"{it['profile']:.0f} / {it['task_context']:.0f} / "
                 f"{it['conversation']:.0f} | {r['written_tokens']:.0f} | "
                 f"{(r['seconds_mean'] or 0):.0f} |")
    L.append("\nPaired differences (95% bootstrap):\n")
    for k, d in rep["paired"].items():
        L.append(f"- {k}: {_ci(d)}")
    L.append(f"\nLearning curve (mean score per {BLOCK} trials):\n")
    for run, c in rep["learning_curve"].items():
        L.append(f"- {run}: " + " ".join(f"{x:.2f}" for x in c))
    t = rep["trajectory"]
    if t:
        L.append(f"\nLearner: {t['batches']} batches, exploration "
                 f"{t['explore_trials']}/{t['trials']} trials "
                 f"({(t['explore_share'] or 0):.3f}); pending "
                 f"{t['pending']}.\n")
        L.append(f"Guarded decisions: {len(t['guarded_changes'])}; free "
                 f"moves: {len(t['free_moves'])}.\n")
        L.append("| Clock | Parameter | From | To | Outcome | Diff vs ref "
                 "| Lower bound (bar) | Anchor diff | Anchor lower bound | "
                 "Est. tokens / trial | Realized tokens / trial |")
        L.append("|---|---|---|---|---|---|---|---|---|---|---|")
        for c in t["guarded_changes"]:
            g = c["guardrail"] or {}
            a = g.get("anchor") or {}
            bar = "0" if g.get("require_gain") else "-eps"
            L.append(
                f"| {c['core_clock']} | {c['parameter']} | {c['from']} | "
                f"{c['to']} | {c['outcome'] or 'pending'} | "
                f"{g.get('diff', '—')} | {g.get('lower_bound', '—')} "
                f"({bar}) | {a.get('diff', '—')} | "
                f"{a.get('lower_bound', '—')}"
                + (f" (-{a['epsilon']})" if "epsilon" in a else "")
                + " | "
                f"{(c.get('evidence') or {}).get('est_tokens_per_trial', '—')}"
                f" | {g.get('realized_token_change', '—')} |")
        L.append("\nFree moves (empty ranges, no guardrail):\n")
        for c in t["free_moves"]:
            L.append(f"- clock {c['core_clock']}: {c['parameter']} "
                     f"{c['from']} -> {c['to']}")
        L.append(f"\nInitial settings: {t['initial']}")
        L.append(f"Final settings: {t['final']}")
    L.append("\nPre-registered criteria:\n")
    v = rep["verdicts"]
    for k in ("must_1_noninferior_to_T", "must_2_fewer_block_tokens_than_T",
              "target_1_within_margin_of_C",
              "target_2_conversation_tightened"):
        if k in v:
            L.append(f"- {k}: {'PASS' if v[k]['pass'] else 'FAIL'} "
                     f"({json.dumps({x: y for x, y in v[k].items() if x != 'pass'})})")
    L.append(f"\nMust: {v.get('must')}; Target: {v.get('target')}")
    return "\n".join(L)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--tag", required=True)
    ap.add_argument("--model", required=True)
    ap.add_argument("--baseline-tag", default=None,
                    help="take A / T / C from this tag's runs")
    ap.add_argument("--json", default=None)
    ap.add_argument("--markdown", default=None)
    args = ap.parse_args(argv)
    rep = build_report(args.tag, args.model, args.baseline_tag)
    md = format_markdown(rep)
    if args.json:
        with open(args.json, "w") as fh:
            json.dump(rep, fh, indent=2, default=str)
    if args.markdown:
        with open(args.markdown, "w") as fh:
            fh.write(md + "\n")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())

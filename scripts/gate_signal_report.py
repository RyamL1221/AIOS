#!/usr/bin/env python3
"""Gate-signal percentiles from saved episode logs (Subtask 13).

For each run, the distribution of the two similarity signals the gates
compare against a threshold:

* retrieval similarity — the ``score`` of every candidate on every
  ``retrieval`` event (what the similarity gate sees);
* novelty ``max_sim`` — on every gated ``write`` event (what the novelty
  gate sees). Null in ``none`` / native mode and on ``update`` / ``noop``
  writes, which are not gated.

Subtask 15 adds, per memory type: retrieval similarity by the
candidate's memory type, novelty ``max_sim`` without exact duplicates
(``max_sim >= 0.999``), and the pairwise redundancy cosine of injected
memories (``redundancy_pairwise``; null in ``none`` mode, so these runs
use permissive static thresholds), plus proposed gate grids (``--grids``)
by the decision (g) rule:

* similarity: {0.0, p25, p50, p75, p90} of the pooled candidates;
* novelty: {p50, p75, p90, 0.99, 1.01} of non-duplicate ``max_sim``;
* redundancy: {p50, p75, p90, 0.99, 1.01} of the pairwise cosine.

    python scripts/gate_signal_report.py logs/episodes/s13_*.jsonl
    python scripts/gate_signal_report.py --json logs/episodes/run.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict, List, Optional

PERCENTILES = (10, 25, 50, 75, 90)
# max_sim at or above this is an exact duplicate (write tiers'
# exact_duplicate_sim default).
EXACT_DUPLICATE_SIM = 0.999


def percentile(values: List[float], p: float) -> Optional[float]:
    """Linear-interpolated percentile (``None`` for no values)."""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    rank = (len(ordered) - 1) * p / 100.0
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (rank - low)


def summarize(values: List[float]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"n": len(values)}
    for p in PERCENTILES:
        value = percentile(values, p)
        out[f"p{p}"] = None if value is None else round(value, 3)
    return out


def _load(path: str) -> List[Dict[str, Any]]:
    events = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return events


def collect(events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Raw gate-signal values of one log (see the module docstring)."""
    mtype: Dict[str, str] = {}
    for e in events:
        if e.get("event") == "write" and e.get("memory_id"):
            mtype.setdefault(e["memory_id"], e.get("memory_type") or "")
    retrieval: List[float] = []
    retrieval_by_type: Dict[str, List[float]] = {}
    max_sim: List[float] = []
    by_type: Dict[str, List[float]] = {}
    nondup: List[float] = []
    nondup_by_type: Dict[str, List[float]] = {}
    pairwise: List[float] = []
    pairwise_by_type: Dict[str, List[float]] = {}
    models: Dict[str, int] = {}
    for e in events:
        if e.get("llm_core"):
            models[e["llm_core"]] = models.get(e["llm_core"], 0) + 1
        if e.get("event") == "retrieval":
            for cand in e.get("candidates") or []:
                score = cand.get("score")
                if isinstance(score, (int, float)):
                    retrieval.append(float(score))
                    retrieval_by_type.setdefault(
                        mtype.get(cand.get("id"), ""), []).append(
                            float(score))
        elif e.get("event") == "write":
            value = e.get("max_sim")
            if isinstance(value, (int, float)):
                t = e.get("memory_type") or ""
                max_sim.append(float(value))
                by_type.setdefault(t, []).append(float(value))
                if value < EXACT_DUPLICATE_SIM:
                    nondup.append(float(value))
                    nondup_by_type.setdefault(t, []).append(float(value))
        elif e.get("event") == "injection":
            for pair in e.get("redundancy_pairwise") or []:
                sim = pair.get("similarity")
                if not isinstance(sim, (int, float)):
                    continue
                pairwise.append(float(sim))
                key = "/".join(sorted((mtype.get(pair.get("a_id"), ""),
                                       mtype.get(pair.get("b_id"), ""))))
                pairwise_by_type.setdefault(key, []).append(float(sim))
    return {
        "model": max(models, key=models.get) if models else "",
        "retrieval": retrieval, "retrieval_by_type": retrieval_by_type,
        "max_sim": max_sim, "max_sim_by_type": by_type,
        "nondup": nondup, "nondup_by_type": nondup_by_type,
        "pairwise": pairwise, "pairwise_by_type": pairwise_by_type,
    }


def _summaries(raw: Dict[str, Any]) -> Dict[str, Any]:
    def by(d):
        return {k: summarize(v) for k, v in sorted(d.items())}

    return {
        "model": raw["model"],
        "retrieval_similarity": summarize(raw["retrieval"]),
        "retrieval_similarity_by_type": by(raw["retrieval_by_type"]),
        "novelty_max_sim": summarize(raw["max_sim"]),
        "novelty_max_sim_by_type": by(raw["max_sim_by_type"]),
        "novelty_max_sim_nondup": summarize(raw["nondup"]),
        "novelty_max_sim_nondup_by_type": by(raw["nondup_by_type"]),
        "redundancy_pairwise": summarize(raw["pairwise"]),
        "redundancy_pairwise_by_type": by(raw["pairwise_by_type"]),
    }


def report_log(path: str) -> Dict[str, Any]:
    """Percentile summaries for one episode log."""
    out = {"run": os.path.splitext(os.path.basename(path))[0]}
    out.update(_summaries(collect(_load(path))))
    return out


def propose_grids(report: Dict[str, Any]) -> Dict[str, List[float]]:
    """Gate grids by the decision (g) rule (module docstring), from one
    report's pooled percentiles; values rounded to 3 places, duplicates
    dropped, sorted."""
    def grid(summary, picks, anchors):
        vals = list(anchors[:1]) if anchors and anchors[0] == 0.0 else []
        for p in picks:
            v = summary.get(f"p{p}")
            if v is not None:
                vals.append(round(v, 3))
        vals += [a for a in anchors if a != 0.0]
        return sorted(dict.fromkeys(vals))

    return {
        "similarity_threshold": grid(
            report["retrieval_similarity"], (25, 50, 75, 90), [0.0]),
        "novelty_threshold": grid(
            report["novelty_max_sim_nondup"], (50, 75, 90), [0.99, 1.01]),
        "redundancy_threshold": grid(
            report["redundancy_pairwise"], (50, 75, 90), [0.99, 1.01]),
    }


def _row(label: str, s: Dict[str, Any]) -> str:
    cells = " ".join(
        f"{'-' if s[f'p{p}'] is None else format(s[f'p{p}'], '.3f'):>6}"
        for p in PERCENTILES)
    return f"    {label:28s} n={s['n']:<5d} {cells}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--grids", action="store_true",
                    help="also print the proposed decision (g) grids")
    args = ap.parse_args()
    reports = [report_log(p) for p in args.paths]
    if args.grids:
        for r in reports:
            r["proposed_grids"] = propose_grids(r)
    if args.json:
        print(json.dumps(reports, indent=2))
        return 0
    head = " ".join(f"{'p' + str(p):>6}" for p in PERCENTILES)
    for r in reports:
        print(f"{r['run']}:")
        print(f"    {'':28s} {'':7s} {head}")
        print(_row("retrieval similarity", r["retrieval_similarity"]))
        for mtype, s in r["retrieval_similarity_by_type"].items():
            print(_row(f"  similarity [{mtype or '?'}]", s))
        print(_row("novelty max_sim", r["novelty_max_sim"]))
        for mtype, s in r["novelty_max_sim_by_type"].items():
            print(_row(f"  max_sim [{mtype}]", s))
        print(_row("novelty max_sim (non-dup)",
                   r["novelty_max_sim_nondup"]))
        for mtype, s in r["novelty_max_sim_nondup_by_type"].items():
            print(_row(f"  non-dup [{mtype}]", s))
        print(_row("redundancy pairwise", r["redundancy_pairwise"]))
        for key, s in r["redundancy_pairwise_by_type"].items():
            print(_row(f"  pair [{key}]", s))
        if args.grids:
            for gate, grid in r["proposed_grids"].items():
                print(f"    grid {gate:22s} {grid}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

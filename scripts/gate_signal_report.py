#!/usr/bin/env python3
"""Gate-signal percentiles from saved episode logs (Subtask 13).

For each run, the distribution of the two similarity signals the gates
compare against a threshold:

* retrieval similarity — the ``score`` of every candidate on every
  ``retrieval`` event (what the similarity gate sees);
* novelty ``max_sim`` — on every gated ``write`` event (what the novelty
  gate sees). Null in ``none`` / native mode and on ``update`` / ``noop``
  writes, which are not gated.

    python scripts/gate_signal_report.py logs/episodes/s13_*.jsonl
    python scripts/gate_signal_report.py --json logs/episodes/run.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
from typing import Any, Dict, List, Optional

PERCENTILES = (10, 25, 50, 75, 90)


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


def report_log(path: str) -> Dict[str, Any]:
    """Percentile summaries for one episode log."""
    retrieval: List[float] = []
    max_sim: List[float] = []
    by_type: Dict[str, List[float]] = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("event") == "retrieval":
                for cand in e.get("candidates") or []:
                    score = cand.get("score")
                    if isinstance(score, (int, float)):
                        retrieval.append(float(score))
            elif e.get("event") == "write":
                value = e.get("max_sim")
                if isinstance(value, (int, float)):
                    max_sim.append(float(value))
                    by_type.setdefault(
                        e.get("memory_type") or "", []).append(float(value))
    return {
        "run": os.path.splitext(os.path.basename(path))[0],
        "retrieval_similarity": summarize(retrieval),
        "novelty_max_sim": summarize(max_sim),
        "novelty_max_sim_by_type": {
            k: summarize(v) for k, v in sorted(by_type.items())},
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
    args = ap.parse_args()
    reports = [report_log(p) for p in args.paths]
    if args.json:
        print(json.dumps(reports, indent=2))
        return 0
    head = " ".join(f"{'p' + str(p):>6}" for p in PERCENTILES)
    for r in reports:
        print(f"{r['run']}:")
        print(f"    {'':28s} {'':7s} {head}")
        print(_row("retrieval similarity", r["retrieval_similarity"]))
        print(_row("novelty max_sim", r["novelty_max_sim"]))
        for mtype, s in r["novelty_max_sim_by_type"].items():
            print(_row(f"  max_sim [{mtype}]", s))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

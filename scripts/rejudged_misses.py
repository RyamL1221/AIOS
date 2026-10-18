#!/usr/bin/env python3
"""Write re-judged missing facts into a copy of an episode log
(Subtask 15).

Takes a run's episode log and the output of Cerebrum's
``rejudge_missing_facts.py`` for that run (one judge call per trial and
replicate). A real fact is MISSING in a trial when at least
``--min-share`` of its replicates judged it relevant and not reflected
(majority by default; single verdicts flip about a quarter of the time,
DEV_STATUS known issue 9). The copy gets each trial's reward
``missing_facts`` replaced by that list, and one ``miss`` event per
missing fact right after its reward, attributed by the same function and
subscriber the kernel uses online. Feed the copy to
``scripts/fast_loop.py replay``.

    python scripts/rejudged_misses.py --log logs/episodes/RUN.jsonl \\
        --audit ../Cerebrum/results/RUN_rejudge/missing_fact_audit.jsonl \\
        --out /tmp/RUN_with_misses.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import defaultdict
from typing import Any, Dict, List

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


def majority_missing(audit_rows: List[Dict[str, Any]],
                     min_share: float = 0.5
                     ) -> Dict[str, List[Dict[str, Any]]]:
    """``{response_text: [missing real fact]}`` from re-judge rows."""
    votes = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    facts: Dict[tuple, Dict[str, Any]] = {}
    for row in audit_rows:
        if row.get("judge_failed"):
            continue
        for f in row["facts"]:
            if f.get("is_decoy") or "relevant" not in f:
                continue
            key = (row["response"], f["fact_id"])
            facts[key] = f
            v = votes[row["response"]][f["fact_id"]]
            v[1] += 1
            if f.get("relevant") and not f.get("reflected"):
                v[0] += 1
    out: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for resp, by_fact in votes.items():
        for fid, (k, n) in sorted(by_fact.items()):
            if n and k / n >= min_share and k > 0:
                f = facts[(resp, fid)]
                out[resp].append({"fact_id": fid, "text": f["text"],
                                  "category": f["category"]})
    return out


class _Capture:
    """Stands in for the episode logger: collects ``miss`` events."""

    def __init__(self):
        self.events: List[Dict[str, Any]] = []

    def log_miss(self, **fields):
        self.events.append({"event": "miss", "ts": None, **fields})


def with_misses(events: List[Dict[str, Any]],
                missing_by_response: Dict[str, List[Dict[str, Any]]]
                ) -> List[Dict[str, Any]]:
    """The events with re-judged missing facts and their miss events."""
    from aios.memory.learner.attribution import derive_fact_value
    from aios.memory.learner.miss_subscriber import MissAttributionSubscriber

    response_of = {}
    for e in events:
        if e.get("event") == "response" and e.get("trial_id") is not None:
            response_of[(e.get("run_id"), str(e["trial_id"]))] = e.get(
                "response_text") or ""
    cap = _Capture()
    sub = MissAttributionSubscriber(cap)
    out: List[Dict[str, Any]] = []
    for e in events:
        if e.get("event") == "miss":
            continue  # replaced by the re-judged misses
        if e.get("event") == "reward":
            resp = response_of.get((e.get("run_id"), str(e.get("trial_id"))))
            missing = [
                {**f, "value": derive_fact_value(f["text"], f["category"])}
                for f in missing_by_response.get(resp, [])
            ]
            e = {**e, "missing_facts": missing}
        out.append(e)
        before = len(cap.events)
        sub.on_event(e)
        for m in cap.events[before:]:
            out.append({**m, "ts": e.get("ts")})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--log", required=True)
    ap.add_argument("--audit", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--min-share", type=float, default=0.5)
    args = ap.parse_args(argv)
    from aios.memory.learner.fast_loop import read_episode_log

    with open(args.audit, encoding="utf-8") as fh:
        audit = [json.loads(l) for l in fh if l.strip()]
    missing = majority_missing(audit, args.min_share)
    events = with_misses(read_episode_log(args.log), missing)
    with open(args.out, "w", encoding="utf-8") as fh:
        for e in events:
            fh.write(json.dumps(e, ensure_ascii=False) + "\n")
    n_miss = sum(1 for e in events if e.get("event") == "miss")
    by_attr = defaultdict(int)
    for e in events:
        if e.get("event") == "miss":
            by_attr[e["attribution"]] += 1
    print(f"{args.out}: {n_miss} miss events {dict(by_attr)} over "
          f"{sum(1 for e in events if e.get('event') == 'reward')} trials")
    return 0


if __name__ == "__main__":
    sys.exit(main())

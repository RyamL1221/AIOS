#!/usr/bin/env python3
"""Offline fact-type report over saved episode logs (Subtask 12).

Types every ``write`` event that carries ``memory_text`` with
``aios.memory.learner.fact_types.type_write``, using the PREVIOUS write
of the same memory_type by the same user (admitted or not) as the
nearest memory. Prints, per run: the fact-type distribution, the share
of profile writes that are ``profile:unchanged``, and how often a
profile write differs from its predecessor only in the ``user_name`` /
``name`` key spelling (keys are never aliased).

    python scripts/fact_type_report.py logs/episodes/s11_*.jsonl \\
        logs/episodes/smoke_*.jsonl
    python scripts/fact_type_report.py --json logs/episodes/s11_tuned.jsonl
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from typing import Any, Dict, List

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from aios.memory.learner.fact_types import (  # noqa: E402
    changed_fields, key_alias_mismatch, parse_object, type_write,
)


def report_log(path: str) -> Dict[str, Any]:
    """Type every text-carrying write in one episode log."""
    previous: Dict[tuple, str] = {}
    types: Counter = Counter()
    decisions: Counter = Counter()
    n_writes = n_typed = n_profile = n_alias = n_alias_only = 0
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if e.get("event") != "write":
                continue
            n_writes += 1
            text = e.get("memory_text")
            if text is None:
                continue
            n_typed += 1
            mtype = e.get("memory_type") or ""
            # admit / reject / update / noop, per memory type. An update
            # or no-op (Subtask 13) is typed like any other write:
            # against the previous write of that type, i.e. the content
            # it replaces.
            decisions[f"{mtype}:{e.get('decision')}"] += 1
            key = (e.get("user_id"), mtype)
            nearest = previous.get(key)
            fact_type, fields = type_write(mtype, text, nearest)
            types[fact_type] += 1
            if mtype == "profile":
                n_profile += 1
                aliases = key_alias_mismatch(text, nearest)
                if aliases:
                    n_alias += 1
                    alias_keys = {k for pair in aliases for k in pair}
                    if set(fields) <= alias_keys:
                        # Differs ONLY in the key spelling, provided the
                        # value under the two spellings is the same.
                        new, old = parse_object(text), parse_object(nearest)
                        for a, b in aliases:
                            new[a] = new.pop(b, new.get(a))
                            old[a] = old.pop(b, old.get(a))
                        if not changed_fields(new, old):
                            n_alias_only += 1
            previous[key] = text
    return {
        "run": os.path.splitext(os.path.basename(path))[0],
        "writes": n_writes,
        "typed": n_typed,
        "fact_types": dict(sorted(types.items())),
        "decisions": dict(sorted(decisions.items())),
        "profile_writes": n_profile,
        "profile_unchanged": types.get("profile:unchanged", 0),
        "profile_key_alias_mismatch": n_alias,
        "profile_alias_only_difference": n_alias_only,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()

    reports: List[Dict[str, Any]] = [
        r for r in (report_log(p) for p in args.paths) if r["typed"]
    ]
    if args.json:
        print(json.dumps(reports, indent=2))
        return 0
    totals: Counter = Counter()
    for r in reports:
        share = (f"{r['profile_unchanged'] / r['profile_writes']:.0%}"
                 if r["profile_writes"] else "-")
        print(f"{r['run']}: {r['typed']} typed writes; profile:unchanged "
              f"{r['profile_unchanged']}/{r['profile_writes']} ({share}); "
              f"user_name/name mismatch {r['profile_key_alias_mismatch']} "
              f"(only difference in {r['profile_alias_only_difference']})")
        for fact_type, n in r["fact_types"].items():
            print(f"    {fact_type:32s} {n}")
        print("    decisions: " + ", ".join(
            f"{k}={n}" for k, n in r["decisions"].items()))
        for k in ("typed", "profile_writes", "profile_unchanged",
                  "profile_key_alias_mismatch",
                  "profile_alias_only_difference"):
            totals[k] += r[k]
    if reports:
        share = (totals["profile_unchanged"] / totals["profile_writes"]
                 if totals["profile_writes"] else 0.0)
        print(f"\nALL {len(reports)} runs: {totals['typed']} typed writes; "
              f"profile:unchanged {totals['profile_unchanged']}/"
              f"{totals['profile_writes']} ({share:.0%}); user_name/name "
              f"mismatch {totals['profile_key_alias_mismatch']} (only "
              f"difference in {totals['profile_alias_only_difference']})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

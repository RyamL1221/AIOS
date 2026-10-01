#!/usr/bin/env python3
"""Sample attributed misses from a saved episode log for a manual
spot-check (Subtask 11 follow-up).

Re-runs miss attribution offline (the same ``attribute_misses`` the live
subscriber uses, via ``scripts/episodes.py``) and prints a seeded sample
as a Markdown table: fact, fact category, attribution, the matched
memory's text (for ``write_gate`` the REJECTED write's text, whose
memory_id is null), the match score, and which rule matched. Reads only
the episode log, so the table is reproducible from the repo:

    python scripts/miss_attribution_spotcheck.py logs/episodes/s11_tuned.jsonl

The table in docs/MISS_ATTRIBUTION.md is this script's output for
``s11_tuned`` at the default ``--n 15 --seed 11``.
"""
from __future__ import annotations

import argparse
import os
import random
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from scripts.episodes import _load_events, fold_run  # noqa: E402


def _cell(text, limit):
    text = " ".join(str(text if text is not None else "-").split())
    if len(text) > limit:
        text = text[:limit - 1] + "…"
    return text.replace("|", "\\|")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", help="logs/episodes/<run_id>.jsonl")
    ap.add_argument("--n", type=int, default=15)
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--text-chars", type=int, default=140,
                    help="truncate the matched memory text to this length")
    args = ap.parse_args()

    trials = fold_run(_load_events(args.path), attribute_offline=True)
    misses = [
        (row["trial"], att)
        for row in trials.values()
        for att in row.get("miss_attributions") or []
    ]
    sample = random.Random(args.seed).sample(misses, min(args.n, len(misses)))

    print(f"<!-- {os.path.basename(args.path)}: {len(sample)} of "
          f"{len(misses)} misses, seed {args.seed} -->")
    print("| # | trial | fact | category | attribution | matched memory "
          "text | memory_id | score | rule |")
    print("|---|---|---|---|---|---|---|---|---|")
    for i, (trial, a) in enumerate(sample, 1):
        mem_id = (a.matched_memory_id or "null")[:8] if (
            a.matched_text is not None) else "-"
        score = "-" if a.match_score is None else f"{a.match_score:.3f}"
        print(f"| {i} | {trial} | {_cell(a.fact_text, 80)} | "
              f"{a.fact_category} | {a.attribution} | "
              f"{_cell(a.matched_text, args.text_chars)} | {mem_id} | "
              f"{score} | {a.match_rule or '-'} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())

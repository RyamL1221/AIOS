#!/usr/bin/env python3
"""Validate the usage labeler against a GPT-5.4 judge (Subtask 9 step 4).

Builds (memory, response) pairs from the Subtask-9 data-collection
episode logs (``logs/episodes/s9_data_*.jsonl``), labels each with the
usage labeler's raw semantic/lexical scores (already in the ``usage``
events) AND with a GPT-5.4 judge (yes/no "did the response use info from
this memory?"), then sweeps the labeler thresholds and reports agreement
(precision / recall / F1 / Cohen's kappa) overall and per model and per
memory_type — so the thresholds are MEASURED, not guessed.

The judge label is the ground truth; the labeler's ``used`` at a given
(u_sem, u_lex) is the prediction. We choose the (u_sem, u_lex) that
maximizes overall F1.

Outputs:
  * tests/fixtures/usage_labels.jsonl — one row per pair:
    {model, memory_type, memory_text, response_text, semantic, lexical,
     judge_label}
  * a printed sweep table + chosen thresholds + per-stratum agreement.

The judge runs via the kernel ``/query`` endpoint (model-only, no
memory), temperature 0. Start the kernel first. Re-running reuses a
cached judge-label file so the (expensive) judge pass is done once.

USAGE:
    # 1. start the kernel (any gate mode; the judge call is model-only)
    # 2. python scripts/validate_usage_labeler.py --judge-model gpt-5.4:azure
"""
from __future__ import annotations

import argparse
import glob
import itertools
import json
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

KERNEL_URL = "http://localhost:8000"

# Map a model name from the run to a compact label for stratification.
_MODEL_FROM_RUN = {
    "s9_data_gpt4o": "gpt-4o",
    "s9_data_gpt4o_b": "gpt-4o",
    "s9_data_qwen": "qwen2.5:7b",
    "s9_data_qwen_b": "qwen2.5:7b",
    "s9_data_llama": "llama3.1:8b",
}

# Fixed judge prompt (temperature 0). Asks a strict yes/no + one-line
# reason about whether the response USED information from the memory.
_JUDGE_SYSTEM = (
    "You are strictly evaluating whether an assistant's response USED "
    "the SPECIFIC information in one stored memory about the user. "
    "Answer 'yes' ONLY if the response concretely reflects that "
    "memory's specific content — e.g. it names the tool/language/"
    "project/fact the memory states, follows the exact style the memory "
    "specifies, or addresses the specific goal/blocker the memory "
    "records. Answer 'no' if the response is generic, could have been "
    "written without the memory, or merely overlaps in topic without "
    "using the memory's specific information. A memory that was "
    "available but whose specific content is not evident in the "
    "response is 'no'. Respond in exactly two lines:\n"
    "USED: yes|no\n"
    "REASON: <one short line>"
)
_JUDGE_USER_TMPL = (
    "MEMORY:\n{memory}\n\nRESPONSE:\n{response}\n\n"
    "Did the response use information from the MEMORY?"
)


def _memory_type_from_text(text: str) -> str:
    """Derive memory_type from the MemoryFormatter natural-language
    prefix on the injected text (falls back to 'other')."""
    t = (text or "").lower()
    if t.startswith("user profile"):
        return "profile"
    if t.startswith("current task context") or t.startswith("task context"):
        return "task_context"
    return "conversation"


def build_pairs(log_glob: str) -> List[Dict[str, Any]]:
    """Join injection + response + usage events per (run_id, trial_id)
    into (memory, response) pairs with the labeler's raw scores."""
    pairs: List[Dict[str, Any]] = []
    for path in sorted(glob.glob(log_glob)):
        run = os.path.splitext(os.path.basename(path))[0]
        model = _MODEL_FROM_RUN.get(run, run)
        # trial_id -> {injected:{id:text}, response:str, usage:{id:label}}
        trials: Dict[str, Dict[str, Any]] = {}
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            tid = str(d.get("trial_id"))
            t = trials.setdefault(
                tid, {"injected": {}, "response": None, "usage": {}}
            )
            e = d.get("event")
            if e == "injection":
                for m in d.get("injected") or []:
                    t["injected"][m.get("id")] = m.get("text", "")
            elif e == "response":
                t["response"] = d.get("response_text", "")
            elif e == "usage":
                for lb in d.get("labels") or []:
                    t["usage"][lb.get("memory_id")] = lb
        for tid, t in trials.items():
            resp = t["response"]
            if not resp:
                continue
            for mid, text in t["injected"].items():
                lb = t["usage"].get(mid)
                if lb is None:
                    continue
                pairs.append({
                    "model": model,
                    "run_id": run,
                    "trial_id": tid,
                    "memory_id": mid,
                    "memory_type": _memory_type_from_text(text),
                    "memory_text": text,
                    "response_text": resp,
                    "semantic": float(lb.get("semantic", 0.0)),
                    "lexical": float(lb.get("lexical", 0.0)),
                })
    return pairs


def judge_pair(memory: str, response: str, judge_model: str) -> Optional[bool]:
    """Ask the judge whether *response* used info from *memory*.
    Returns True/False, or None on failure."""
    backend = "azure" if ":azure" in judge_model else (
        judge_model.split(":")[-1] if ":" in judge_model else "ollama"
    )
    name = judge_model.split(":")[0]
    body = {
        "agent_name": "usage_judge",
        "query_type": "llm",
        "query_data": {
            "llms": [{"name": name, "backend": backend}],
            "messages": [
                {"role": "system", "content": _JUDGE_SYSTEM},
                {"role": "user", "content": _JUDGE_USER_TMPL.format(
                    memory=memory, response=response,
                )},
            ],
            "action_type": "chat",
            "temperature": 0.0,
        },
    }
    try:
        r = requests.post(f"{KERNEL_URL}/query", json=body, timeout=120)
        d = r.json()
        msg = d.get("response", {})
        msg = msg.get("response_message") if isinstance(msg, dict) else msg
        if not msg:
            return None
        m = re.search(r"USED:\s*(yes|no)", str(msg), re.IGNORECASE)
        if not m:
            # Fall back: any leading yes/no.
            m = re.search(r"\b(yes|no)\b", str(msg), re.IGNORECASE)
        if not m:
            return None
        return m.group(1).lower() == "yes"
    except Exception:
        return None


# --------------------------------------------------------------------------
# Agreement metrics
# --------------------------------------------------------------------------
def _prf(pred: List[bool], truth: List[bool]) -> Dict[str, float]:
    tp = sum(1 for p, t in zip(pred, truth) if p and t)
    fp = sum(1 for p, t in zip(pred, truth) if p and not t)
    fn = sum(1 for p, t in zip(pred, truth) if not p and t)
    tn = sum(1 for p, t in zip(pred, truth) if not p and not t)
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    n = len(pred)
    po = (tp + tn) / n if n else 0.0
    p_pred1 = (tp + fp) / n if n else 0.0
    p_true1 = (tp + fn) / n if n else 0.0
    pe = p_pred1 * p_true1 + (1 - p_pred1) * (1 - p_true1)
    kappa = (po - pe) / (1 - pe) if (1 - pe) else 0.0
    return {
        "n": n, "precision": prec, "recall": rec, "f1": f1,
        "kappa": kappa, "tp": tp, "fp": fp, "fn": fn, "tn": tn,
    }


def _predict(rows: List[dict], u_sem: float, u_lex: float) -> List[bool]:
    return [
        (r["semantic"] >= u_sem or r["lexical"] >= u_lex) for r in rows
    ]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge-model", default="gpt-5.4:azure")
    ap.add_argument(
        "--log-glob", default="logs/episodes/s9_data_*.jsonl"
    )
    ap.add_argument(
        "--judge-cache", default="/tmp/s9_judge_cache.jsonl",
        help="Cache of judge labels so the judge pass runs once.",
    )
    ap.add_argument(
        "--fixture", default="tests/fixtures/usage_labels.jsonl"
    )
    ap.add_argument("--limit", type=int, default=0,
                    help="Cap number of pairs judged (0 = all).")
    args = ap.parse_args()

    pairs = build_pairs(args.log_glob)
    print(f"Built {len(pairs)} (memory, response) pairs from "
          f"{args.log_glob}")
    if args.limit:
        pairs = pairs[: args.limit]

    # --- Judge pass (cached) ---
    cache: Dict[str, bool] = {}
    if os.path.exists(args.judge_cache):
        for line in open(args.judge_cache):
            line = line.strip()
            if line:
                rec = json.loads(line)
                cache[rec["key"]] = rec["judge_label"]

    def _key(p):
        return f"{p['run_id']}|{p['trial_id']}|{p['memory_id']}"

    labeled: List[dict] = []
    cache_f = open(args.judge_cache, "a", encoding="utf-8")
    judged = 0
    for i, p in enumerate(pairs):
        k = _key(p)
        if k in cache:
            jl = cache[k]
        else:
            jl = judge_pair(
                p["memory_text"], p["response_text"], args.judge_model
            )
            if jl is None:
                continue  # skip un-judgeable pair
            cache[k] = jl
            cache_f.write(json.dumps({"key": k, "judge_label": jl}) + "\n")
            cache_f.flush()
            judged += 1
            if judged % 20 == 0:
                print(f"  judged {judged} new pairs...")
            time.sleep(0.05)
        row = dict(p)
        row["judge_label"] = bool(jl)
        labeled.append(row)
    cache_f.close()
    print(f"Judged {len(labeled)} pairs "
          f"({judged} new, {len(labeled) - judged} cached)")

    # --- Save fixture ---
    os.makedirs(os.path.dirname(args.fixture), exist_ok=True)
    with open(args.fixture, "w", encoding="utf-8") as f:
        for row in labeled:
            f.write(json.dumps({
                "model": row["model"],
                "memory_type": row["memory_type"],
                "memory_text": row["memory_text"],
                "response_text": row["response_text"],
                "semantic": row["semantic"],
                "lexical": row["lexical"],
                "judge_label": row["judge_label"],
            }) + "\n")
    print(f"Wrote fixture: {args.fixture} ({len(labeled)} rows)")

    truth = [r["judge_label"] for r in labeled]
    pos = sum(truth)
    print(f"Judge positives: {pos}/{len(truth)} "
          f"({pos / max(1, len(truth)):.1%})")

    # --- Threshold sweep (maximize overall F1) ---
    sem_grid = [round(x, 2) for x in
                [0.20, 0.25, 0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60]]
    lex_grid = [round(x, 2) for x in
                [0.10, 0.15, 0.20, 0.25, 0.30, 0.40, 0.50]]
    best = None
    print("\nSweep (overall): u_sem u_lex ->  P     R     F1    kappa")
    for u_sem, u_lex in itertools.product(sem_grid, lex_grid):
        pred = _predict(labeled, u_sem, u_lex)
        m = _prf(pred, truth)
        if best is None or m["f1"] > best[2]["f1"]:
            best = (u_sem, u_lex, m)
    # Print a compact slice of the sweep around the best.
    for u_sem in sem_grid:
        for u_lex in lex_grid:
            pred = _predict(labeled, u_sem, u_lex)
            m = _prf(pred, truth)
            star = " *" if (u_sem, u_lex) == (best[0], best[1]) else ""
            if m["f1"] >= best[2]["f1"] - 0.05:
                print(f"  {u_sem:.2f}  {u_lex:.2f}  -> "
                      f"{m['precision']:.3f} {m['recall']:.3f} "
                      f"{m['f1']:.3f} {m['kappa']:.3f}{star}")

    u_sem, u_lex, bm = best
    print(f"\nCHOSEN (max overall F1): u_sem={u_sem} u_lex={u_lex}")
    print(f"  precision={bm['precision']:.3f} recall={bm['recall']:.3f} "
          f"f1={bm['f1']:.3f} kappa={bm['kappa']:.3f} n={bm['n']}")

    # --- Per-stratum agreement at the chosen thresholds ---
    def _stratum(name, subset):
        if not subset:
            return
        pred = _predict(subset, u_sem, u_lex)
        tr = [r["judge_label"] for r in subset]
        m = _prf(pred, tr)
        print(f"  {name:28s} n={m['n']:3d} P={m['precision']:.3f} "
              f"R={m['recall']:.3f} F1={m['f1']:.3f} "
              f"kappa={m['kappa']:.3f}")

    print("\nPer-model agreement (at chosen thresholds):")
    for model in sorted({r["model"] for r in labeled}):
        _stratum(model, [r for r in labeled if r["model"] == model])
    print("\nPer-memory_type agreement (at chosen thresholds):")
    for mt in sorted({r["memory_type"] for r in labeled}):
        _stratum(mt, [r for r in labeled if r["memory_type"] == mt])

    print("\nDONE. Set config defaults to the chosen thresholds and "
          "record the chosen-point F1 in the fixture regression test.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

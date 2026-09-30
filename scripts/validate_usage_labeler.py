#!/usr/bin/env python3
"""Validate the usage labeler with KNOWN NEGATIVES (Subtask 10 follow-up).

Subtask 9's validation was base-rate-dominated: the injected memories are
almost always used, so the judge labeled ~99% "used" and F1 was
uninformative. This version adds constructed negatives so the validation
can actually discriminate:

* POSITIVES — each injected memory paired with its trial's response (the
  labeler's own semantic/lexical scores come from the ``usage`` events).
* DIFFERENT-USER CONTROLS — for each response, up to 2 same-``memory_type``
  memories drawn from a DIFFERENT user. "Not used" by construction (the
  response's user never had that memory).
* HARD NEGATIVES — memories of the SAME user that existed but were NOT
  part of this trial's injected set (so the response could not have used
  them). Available on early trials before memories fully accumulate.

Exact-duplicate memory texts within a trial are removed before sampling.
The labeler's semantic/lexical scores for constructed pairs are recomputed
with the shared MiniLM model (the same code the kernel runs).

Each pair is labeled by a GPT-5.4 judge with the ORIGINAL (lenient)
prompt (temperature 0), via the kernel ``/query`` endpoint. We report:

* the JUDGE-BIAS CHECK — the judge's "used" rate on the different-user
  controls (which are not-used by construction);
* a threshold sweep choosing (u_sem, u_lex) by BALANCED ACCURACY;
* at the chosen point: ROC AUC, balanced accuracy, per-class F1,
  precision, recall — overall and per model and per memory_type, with
  Cohen's kappa only where a stratum has >= 10 of each label.

The labeled sample (positives + negatives) is written to
``tests/fixtures/usage_labels.jsonl`` with ``source`` /
``construction_label`` / ``judge_label`` per row.

USAGE:
    # start the kernel first (any gate mode; judge is model-only)
    python scripts/validate_usage_labeler.py --judge-model gpt-5.4:azure
"""
from __future__ import annotations

import argparse
import glob
import itertools
import json
import os
import random
import re
import sys
import time
from collections import defaultdict
from typing import Any, Dict, List, Optional

import requests

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

KERNEL_URL = "http://localhost:8000"

_MODEL_FROM_RUN = {
    "s9_data_gpt4o": "gpt-4o", "s9_data_gpt4o_b": "gpt-4o",
    "s9_data_qwen": "qwen2.5:7b", "s9_data_qwen_b": "qwen2.5:7b",
    "s9_data_llama": "llama3.1:8b",
}

# ORIGINAL lenient judge prompt (Subtask 9's first pass), used for BOTH
# the judge-bias check on controls AND the main labeling, so the two are
# comparable. Deliberately NOT the later tightened wording.
_JUDGE_SYSTEM = (
    "You are evaluating whether an assistant's response actually used "
    "information from a specific stored memory about the user. Answer "
    "strictly whether the response draws on, reflects, or is shaped by "
    "the memory's information — including tone/style preferences, not "
    "only verbatim facts. Respond in exactly two lines:\n"
    "USED: yes|no\n"
    "REASON: <one short line>"
)
_JUDGE_USER_TMPL = (
    "MEMORY:\n{memory}\n\nRESPONSE:\n{response}\n\n"
    "Did the response use information from the MEMORY?"
)


def _memory_type_from_text(text: str) -> str:
    t = (text or "").lower()
    if t.startswith("user profile"):
        return "profile"
    if t.startswith("current task context") or t.startswith("task context"):
        return "task_context"
    return "conversation"


def _base_user(uid: str) -> str:
    """Strip the run/method suffix so cross-user comparison works within
    a run (e.g. 'emily_chen_s9_data_qwen_s0__kernel_shared' -> the
    user-identifying prefix)."""
    return uid or ""


def _score_pair(labeler, mem_text: str, response: str):
    """Recompute (semantic, lexical) for a constructed pair via the
    shared labeler (same MiniLM the kernel uses)."""
    labels = labeler.label_trial(
        [{"memory_id": "x", "text": mem_text}], response
    )
    if not labels:
        return 0.0, 0.0
    return labels[0].semantic, labels[0].lexical


def build_dataset(log_glob: str, seed: int = 13) -> List[Dict[str, Any]]:
    """Build positives + different-user controls + hard negatives from
    the Subtask-9 episode logs. Returns rows with raw labeler scores,
    a ``source`` and a ``construction_label`` (None for positives, whose
    ground truth comes only from the judge)."""
    from aios.memory.learner.usage import UsageLabeler
    from aios.memory.manager import MemoryManager

    labeler = UsageLabeler(
        model_getter=MemoryManager._get_redundancy_model,
    )
    rng = random.Random(seed)
    rows: List[Dict[str, Any]] = []

    for path in sorted(glob.glob(log_glob)):
        run = os.path.splitext(os.path.basename(path))[0]
        model = _MODEL_FROM_RUN.get(run, run)

        # Per-trial state + a run-wide memory pool (id -> text/user/type).
        trials: Dict[str, Dict[str, Any]] = {}
        pool: Dict[str, Dict[str, str]] = {}
        user_all_ids: Dict[str, set] = defaultdict(set)
        for line in open(path, encoding="utf-8"):
            line = line.strip()
            if not line:
                continue
            d = json.loads(line)
            tid = str(d.get("trial_id"))
            t = trials.setdefault(
                tid, {"injected": {}, "response": None,
                      "usage": {}, "user": None}
            )
            e = d.get("event")
            if e == "injection":
                t["user"] = d.get("user_id")
                for m in d.get("injected") or []:
                    mid, txt = m.get("id"), m.get("text", "")
                    t["injected"][mid] = txt
                    pool[mid] = {
                        "text": txt, "user": d.get("user_id"),
                        "type": _memory_type_from_text(txt),
                    }
                    user_all_ids[d.get("user_id")].add(mid)
            elif e == "response":
                t["response"] = d.get("response_text", "")
            elif e == "usage":
                for lb in d.get("labels") or []:
                    t["usage"][lb.get("memory_id")] = lb

        for tid, t in trials.items():
            resp = t["response"]
            user = t["user"]
            if not resp or not user:
                continue

            # Dedup exact-duplicate texts WITHIN the trial's injected set.
            seen_txt = set()
            inj_items = []
            for mid, txt in t["injected"].items():
                if txt in seen_txt:
                    continue
                seen_txt.add(txt)
                inj_items.append((mid, txt))

            # --- POSITIVES (injected memories; labeler scores from log) ---
            for mid, txt in inj_items:
                lb = t["usage"].get(mid)
                if lb is None:
                    continue
                rows.append({
                    "model": model, "run_id": run, "trial_id": tid,
                    "memory_id": mid, "memory_type":
                    _memory_type_from_text(txt),
                    "memory_text": txt, "response_text": resp,
                    "semantic": float(lb.get("semantic", 0.0)),
                    "lexical": float(lb.get("lexical", 0.0)),
                    "source": "positive", "construction_label": None,
                })

            inj_ids = {mid for mid, _ in inj_items}
            inj_texts = {txt for _, txt in inj_items}

            # --- DIFFERENT-USER CONTROLS (not-used by construction) ---
            # Up to 2 same-type memories from a DIFFERENT user.
            by_type_other = defaultdict(list)
            for pid, meta in pool.items():
                if meta["user"] == user:
                    continue
                if meta["text"] in inj_texts:
                    continue  # avoid an accidental true-positive text
                by_type_other[meta["type"]].append((pid, meta["text"]))
            for mid, txt in inj_items:
                mt = _memory_type_from_text(txt)
                cands = [c for c in by_type_other.get(mt, [])
                         if c[1] != txt]
                rng.shuffle(cands)
                # One different-user control per injected memory keeps the
                # negative set well above the >=150 target without an
                # unjudgeably large sample (the pool is large).
                for pid, ptxt in cands[:1]:
                    sem, lex = _score_pair(labeler, ptxt, resp)
                    rows.append({
                        "model": model, "run_id": run, "trial_id": tid,
                        "memory_id": pid, "memory_type": mt,
                        "memory_text": ptxt, "response_text": resp,
                        "semantic": sem, "lexical": lex,
                        "source": "diff_user", "construction_label": False,
                    })

            # --- HARD NEGATIVES (same user, NOT injected this trial) ---
            hard = [
                pid for pid in user_all_ids[user]
                if pid not in inj_ids
                and pool[pid]["text"] not in inj_texts
            ]
            rng.shuffle(hard)
            for pid in hard[:2]:
                ptxt = pool[pid]["text"]
                sem, lex = _score_pair(labeler, ptxt, resp)
                rows.append({
                    "model": model, "run_id": run, "trial_id": tid,
                    "memory_id": pid,
                    "memory_type": _memory_type_from_text(ptxt),
                    "memory_text": ptxt, "response_text": resp,
                    "semantic": sem, "lexical": lex,
                    "source": "hard_neg", "construction_label": False,
                })
    return rows


def judge_pair(memory: str, response: str, judge_model: str) -> Optional[bool]:
    backend = "azure" if ":azure" in judge_model else (
        judge_model.split(":")[-1] if ":" in judge_model else "ollama"
    )
    name = judge_model.split(":")[0]
    body = {
        "agent_name": "usage_judge", "query_type": "llm",
        "query_data": {
            "llms": [{"name": name, "backend": backend}],
            "messages": [
                {"role": "system", "content": _JUDGE_SYSTEM},
                {"role": "user", "content": _JUDGE_USER_TMPL.format(
                    memory=memory, response=response)},
            ],
            "action_type": "chat", "temperature": 0.0,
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
            m = re.search(r"\b(yes|no)\b", str(msg), re.IGNORECASE)
        return m.group(1).lower() == "yes" if m else None
    except Exception:
        return None


# --------------------------------------------------------------------------
# Metrics
# --------------------------------------------------------------------------
def _confusion(pred: List[bool], truth: List[bool]):
    tp = sum(1 for p, t in zip(pred, truth) if p and t)
    fp = sum(1 for p, t in zip(pred, truth) if p and not t)
    fn = sum(1 for p, t in zip(pred, truth) if not p and t)
    tn = sum(1 for p, t in zip(pred, truth) if not p and not t)
    return tp, fp, fn, tn


def metrics(pred: List[bool], truth: List[bool]) -> Dict[str, float]:
    tp, fp, fn, tn = _confusion(pred, truth)
    n = len(pred)
    prec = tp / (tp + fp) if (tp + fp) else 0.0
    rec = tp / (tp + fn) if (tp + fn) else 0.0  # TPR / sensitivity
    tnr = tn / (tn + fp) if (tn + fp) else 0.0  # specificity
    bal_acc = (rec + tnr) / 2
    f1_pos = (2 * prec * rec / (prec + rec)) if (prec + rec) else 0.0
    # negative-class F1
    prec_n = tn / (tn + fn) if (tn + fn) else 0.0
    rec_n = tnr
    f1_neg = (2 * prec_n * rec_n / (prec_n + rec_n)) if (prec_n + rec_n) else 0.0
    po = (tp + tn) / n if n else 0.0
    p_pred1 = (tp + fp) / n if n else 0.0
    p_true1 = (tp + fn) / n if n else 0.0
    pe = p_pred1 * p_true1 + (1 - p_pred1) * (1 - p_true1)
    kappa = (po - pe) / (1 - pe) if (1 - pe) else 0.0
    return {
        "n": n, "pos": tp + fn, "neg": tn + fp,
        "precision": prec, "recall": rec, "specificity": tnr,
        "bal_acc": bal_acc, "f1_pos": f1_pos, "f1_neg": f1_neg,
        "kappa": kappa,
    }


def roc_auc(scores: List[float], truth: List[bool]) -> float:
    """ROC AUC via the rank statistic (Mann-Whitney U)."""
    pos = [s for s, t in zip(scores, truth) if t]
    neg = [s for s, t in zip(scores, truth) if not t]
    if not pos or not neg:
        return float("nan")
    # rank all, average ties
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1  # 1-based average rank
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    sum_pos = sum(ranks[i] for i in range(len(scores)) if truth[i])
    n_p, n_n = len(pos), len(neg)
    auc = (sum_pos - n_p * (n_p + 1) / 2) / (n_p * n_n)
    return auc


def _predict(rows, u_sem, u_lex):
    return [(r["semantic"] >= u_sem or r["lexical"] >= u_lex) for r in rows]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--judge-model", default="gpt-5.4:azure")
    ap.add_argument("--log-glob", default="logs/episodes/s9_data_*.jsonl")
    ap.add_argument("--judge-cache", default="/tmp/s10_judge_cache.jsonl")
    ap.add_argument("--fixture", default="tests/fixtures/usage_labels.jsonl")
    args = ap.parse_args()

    rows = build_dataset(args.log_glob)
    by_src = defaultdict(int)
    for r in rows:
        by_src[r["source"]] += 1
    print(f"Built {len(rows)} pairs: {dict(by_src)}")

    # --- Judge pass (cached) ---
    cache: Dict[str, bool] = {}
    if os.path.exists(args.judge_cache):
        for line in open(args.judge_cache):
            line = line.strip()
            if line:
                rec = json.loads(line)
                cache[rec["key"]] = rec["judge_label"]

    def _key(p):
        return f"{p['run_id']}|{p['trial_id']}|{p['source']}|{p['memory_id']}"

    labeled: List[dict] = []
    cf = open(args.judge_cache, "a", encoding="utf-8")
    new = 0
    for p in rows:
        k = _key(p)
        if k in cache:
            jl = cache[k]
        else:
            jl = judge_pair(p["memory_text"], p["response_text"],
                            args.judge_model)
            if jl is None:
                continue
            cache[k] = jl
            cf.write(json.dumps({"key": k, "judge_label": jl}) + "\n")
            cf.flush()
            new += 1
            if new % 25 == 0:
                print(f"  judged {new} new...")
            time.sleep(0.03)
        row = dict(p)
        row["judge_label"] = bool(jl)
        labeled.append(row)
    cf.close()
    print(f"Judged {len(labeled)} pairs ({new} new)")

    # --- Judge-bias check on different-user controls ---
    controls = [r for r in labeled if r["source"] == "diff_user"]
    ctrl_used = sum(1 for r in controls if r["judge_label"])
    ctrl_rate = ctrl_used / len(controls) if controls else 0.0
    print(f"\nJUDGE-BIAS CHECK: judge 'used' rate on different-user "
          f"controls = {ctrl_used}/{len(controls)} ({ctrl_rate:.1%})")
    if ctrl_rate > 0.10:
        print("  ** ABOVE 10%: the judge labels some by-construction "
              "not-used controls as 'used'. Reporting labeler agreement "
              "against BOTH construction labels and judge labels below.")

    # --- Ground-truth choice ---
    # For negatives, construction label is authoritative (not-used).
    # For positives, use the judge (no construction label).
    def truth_construction(r):
        if r["construction_label"] is not None:
            return r["construction_label"]
        return r["judge_label"]

    truth_c = [truth_construction(r) for r in labeled]
    truth_j = [r["judge_label"] for r in labeled]

    # --- Sweep by balanced accuracy (against construction-truth) ---
    sem_grid = [round(x, 2) for x in
                [0.30, 0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65, 0.70]]
    lex_grid = [round(x, 2) for x in
                [0.15, 0.20, 0.25, 0.30, 0.35, 0.40, 0.50]]
    best = None
    for u_sem, u_lex in itertools.product(sem_grid, lex_grid):
        pred = _predict(labeled, u_sem, u_lex)
        m = metrics(pred, truth_c)
        if best is None or m["bal_acc"] > best[2]["bal_acc"]:
            best = (u_sem, u_lex, m)
    u_sem, u_lex, bm = best
    print(f"\nCHOSEN (max balanced accuracy vs construction truth): "
          f"u_sem={u_sem} u_lex={u_lex}")

    def report(truth, tag):
        print(f"\n=== Agreement vs {tag} (chosen thresholds) ===")
        combined = [max(r["semantic"], r["lexical"]) for r in labeled]
        auc = roc_auc(combined, truth)
        pred = _predict(labeled, u_sem, u_lex)
        m = metrics(pred, truth)
        print(f"OVERALL n={m['n']} pos={m['pos']} neg={m['neg']} "
              f"ROC_AUC={auc:.3f} bal_acc={m['bal_acc']:.3f} "
              f"P={m['precision']:.3f} R={m['recall']:.3f} "
              f"spec={m['specificity']:.3f} F1+={m['f1_pos']:.3f} "
              f"F1-={m['f1_neg']:.3f}"
              + (f" kappa={m['kappa']:.3f}"
                 if (m['pos'] >= 10 and m['neg'] >= 10) else " kappa=n/a"))
        for dim, key in [("model", "model"),
                         ("memory_type", "memory_type")]:
            print(f"  by {dim}:")
            for val in sorted({r[key] for r in labeled}):
                sub = [r for r in labeled if r[key] == val]
                st = [tr for r, tr in zip(labeled, truth) if r[key] == val]
                sp = _predict(sub, u_sem, u_lex)
                sm = metrics(sp, st)
                sc = [max(r["semantic"], r["lexical"]) for r in sub]
                sa = roc_auc(sc, st)
                kap = (f"{sm['kappa']:.3f}"
                       if (sm['pos'] >= 10 and sm['neg'] >= 10)
                       else "insufficient negatives")
                print(f"    {val:14s} n={sm['n']:3d} "
                      f"pos={sm['pos']:3d} neg={sm['neg']:3d} "
                      f"AUC={sa if sa==sa else float('nan'):.3f} "
                      f"balacc={sm['bal_acc']:.3f} "
                      f"P={sm['precision']:.3f} R={sm['recall']:.3f} "
                      f"spec={sm['specificity']:.3f} kappa={kap}")

    report(truth_c, "CONSTRUCTION labels")
    if ctrl_rate > 0.10:
        report(truth_j, "JUDGE labels")

    # --- Save fixture ---
    os.makedirs(os.path.dirname(args.fixture), exist_ok=True)
    with open(args.fixture, "w", encoding="utf-8") as f:
        for r in labeled:
            f.write(json.dumps({
                "model": r["model"], "memory_type": r["memory_type"],
                "source": r["source"],
                "memory_text": r["memory_text"],
                "response_text": r["response_text"],
                "semantic": round(r["semantic"], 6),
                "lexical": round(r["lexical"], 6),
                "construction_label": r["construction_label"],
                "judge_label": r["judge_label"],
            }) + "\n")
    print(f"\nWrote fixture: {args.fixture} ({len(labeled)} rows)")
    print(f"Recorded chosen: u_sem={u_sem} u_lex={u_lex} "
          f"balanced_accuracy(vs construction)={bm['bal_acc']:.4f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

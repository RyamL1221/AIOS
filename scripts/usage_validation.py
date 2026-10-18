#!/usr/bin/env python3
"""Usage-labeler re-validation on the fixed dataset (Subtask 15).

Builds labeled (memory, response) pairs from pm_v1 episode logs and
scores them with the old (v1) and redesigned (v2) labeler features.

Pair kinds, per trial:

* ``injected`` — the memories injected into the prompt. Their label
  comes from a judge (``judge`` subcommand, GPT-5.4): used or not.
* ``hard``     — the SAME user's stored memories that were NOT injected
  in that trial. They cannot have been used: label 0 by construction.
  They share the user's vocabulary, which is what defeated v1.
* ``easy``     — memories of OTHER users (the Subtask-10 negatives).

SUBCOMMANDS:
    pairs LOG... --out pairs.jsonl     build pairs (+ features)
    judge --pairs P --out labels.jsonl GPT-5.4 judge for injected pairs
    counterfactual --pairs P --labels L --out cf.jsonl [--n 50]
                                       regenerate qwen answers at T=0
                                       with / without a memory, judge
                                       whether its content disappeared
    evaluate --pairs P --labels L      thresholds on a train split by
                                       user, held-out metrics
    relabel LOG --out COPY [--config]  rewrite the log's usage events with
                                       the configured labeler (v2)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from collections import defaultdict
from typing import Any, Dict, List, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

DEFAULT_DATASET = os.path.join(
    os.path.dirname(_ROOT), "Cerebrum", "benchmarks", "shared_memory",
    "datasets", "pm_v1.json")


# ---------------------------------------------------------------------------
# Pairs
# ---------------------------------------------------------------------------
def _read(path):
    from aios.memory.learner.fast_loop import read_episode_log
    return read_episode_log(path)


def _user_key(user_id: str, keys: List[str]) -> Optional[str]:
    for k in keys:
        if user_id.startswith(k + "_"):
            return k
    return None


def pair_id(row: Dict[str, Any]) -> str:
    blob = f"{row['run']}|{row['trial']}|{row['memory_id']}|{row['kind']}"
    return hashlib.sha1(blob.encode()).hexdigest()[:16]


def build_pairs(log_paths: List[str], dataset_path: str = DEFAULT_DATASET,
                easy_per_trial: int = 3, seed: int = 15
                ) -> List[Dict[str, Any]]:
    """Pairs from pm_v1 episode logs (see the module docstring)."""
    from aios.memory.memory_formatter import format_memory

    with open(dataset_path, encoding="utf-8") as fh:
        ds = json.load(fh)
    users = {u["user_key"]: u for u in ds["users"]}
    keys = sorted(users, key=len, reverse=True)
    rng = random.Random(seed)
    rows: List[Dict[str, Any]] = []
    for path in log_paths:
        events = _read(path)
        run = os.path.splitext(os.path.basename(path))[0]
        mtype: Dict[str, str] = {}
        for e in events:
            if e.get("event") == "write" and e.get("memory_id"):
                mtype.setdefault(e["memory_id"], e.get("memory_type") or "")
        by_user = defaultdict(lambda: defaultdict(list))
        for e in events:
            if e.get("trial_id") is None or not e.get("user_id"):
                continue
            by_user[e["user_id"]][int(e["trial_id"])].append(e)

        # Each user's stored memories as of each trial (latest text).
        trial_ctx = {}
        for uid, trials in by_user.items():
            ukey = _user_key(uid, keys)
            if ukey is None:
                continue
            latest: Dict[str, str] = {}
            for idx, t in enumerate(sorted(trials)):
                evs = trials[t]
                retr = next((e for e in evs if e["event"] == "retrieval"),
                            None)
                inj = next((e for e in evs if e["event"] == "injection"),
                           None)
                resp = next((e for e in evs if e["event"] == "response"),
                            None)
                # Writes before the query (profile / task) are in the
                # candidates; carry their text.
                cands = {}
                for c in (retr or {}).get("candidates") or []:
                    if c.get("id"):
                        cands[c["id"]] = c.get("text") or ""
                for mid, txt in cands.items():
                    latest[mid] = txt
                stored = dict(latest)
                if retr and inj and resp and resp.get("response_text"):
                    trial_ctx[(uid, t)] = {
                        "user_id": uid, "user_key": ukey,
                        "query": users[ukey]["interactions"][idx][
                            "follow_up_query"],
                        "interaction": idx,
                        "response": resp["response_text"],
                        "model": resp.get("model") or resp.get("llm_core"),
                        "injected": {i["id"]: i.get("text") or ""
                                     for i in inj.get("injected") or []
                                     if i.get("id")},
                        "candidates": cands, "stored": stored,
                        "block": inj.get("memory_block_text") or "",
                    }
                # Writes after the response (conversation) join the store
                # for later trials.
                for e in evs:
                    if (e["event"] == "write" and e.get("memory_id")
                            and e.get("decision") in ("admit", "update")):
                        latest[e["memory_id"]] = e.get("memory_text") or ""

        def fmt(mid, text):
            return format_memory(text, {"memory_type": mtype.get(mid, "")})

        all_user_mems = defaultdict(dict)
        for (uid, t), ctx in trial_ctx.items():
            for mid, txt in ctx["stored"].items():
                all_user_mems[uid][mid] = txt
        for (uid, t), ctx in sorted(trial_ctx.items(),
                                    key=lambda kv: (kv[0][0], kv[0][1])):
            others_pool = {mid: fmt(mid, txt)
                           for mid, txt in ctx["candidates"].items()}
            base = {
                "run": run, "trial": str(t), "user_id": uid,
                "user_key": ctx["user_key"], "model": ctx["model"],
                "interaction": ctx["interaction"], "query": ctx["query"],
                "response": ctx["response"],
            }

            inj_block = ctx.get("block")

            def add(mid, text, kind, source_user=None):
                ctx_others = [v for k, v in others_pool.items() if k != mid]
                for k, v in ctx["injected"].items():
                    if k != mid and v not in ctx_others:
                        ctx_others.append(v)
                row = dict(base, memory_id=mid, kind=kind,
                           memory_type=mtype.get(mid, ""),
                           text=text, others=ctx_others,
                           injected_others=[
                               v for k, v in ctx["injected"].items()
                               if k != mid],
                           block=inj_block if kind == "injected" else None,
                           source_user=source_user or uid)
                row["pair_id"] = pair_id(row)
                rows.append(row)

            for mid, text in ctx["injected"].items():
                # Profile / task-context memories are re-rendered from
                # their raw JSON with the CURRENT formatter, so features
                # match what the kernel injects today.
                raw = ctx["stored"].get(mid)
                if raw and mtype.get(mid) in ("profile", "task_context"):
                    text = fmt(mid, raw)
                add(mid, text, "injected")
            for mid, txt in ctx["stored"].items():
                if mid not in ctx["injected"]:
                    add(mid, fmt(mid, txt), "hard")
            other_users = sorted(u for u in all_user_mems if u != uid)
            pool = [(u, mid, txt) for u in other_users
                    for mid, txt in sorted(all_user_mems[u].items())]
            for u, mid, txt in rng.sample(pool, min(easy_per_trial,
                                                    len(pool))):
                add(mid, fmt(mid, txt), "easy", source_user=u)
    return rows


# ---------------------------------------------------------------------------
# Features
# ---------------------------------------------------------------------------
def add_features(rows: List[Dict[str, Any]], model_getter=None) -> None:
    """v1 (semantic, lexical) and v2 (specific lexical, semantic
    margins) features, in place."""
    from aios.memory.learner.usage import (
        _distinctive_tokens, _split_sentences, semantic_margins,
        specific_lexical,
    )

    if model_getter is None:
        from aios.memory.manager import MemoryManager
        model_getter = MemoryManager._get_redundancy_model
    model = model_getter()
    cache: Dict[str, Any] = {}

    def enc(texts):
        need = [t for t in dict.fromkeys(texts) if t not in cache]
        if need:
            for t, v in zip(need, model.encode(need)):
                cache[t] = v
        return [cache[t] for t in texts]

    for row in rows:
        sents = _split_sentences(row["response"])
        sent_embs = enc(sents) if sents else []
        mem_emb = enc([row["text"]]) if row["text"].strip() else None
        others = [o for o in row["others"] if o.strip()] + (
            [row["query"]] if row.get("query") else [])
        other_embs = enc(others) if others else []
        best, mg, ms = semantic_margins(mem_emb, other_embs, sent_embs)
        resp_tokens = _distinctive_tokens(row["response"])
        mem_tokens = _distinctive_tokens(row["text"])
        lex_v1 = (len(mem_tokens & resp_tokens) / len(mem_tokens)
                  if mem_tokens else 0.0)
        spec, n_spec, n_hit = specific_lexical(
            row["text"], row["others"], row.get("query"), resp_tokens)
        row["f"] = {
            "sem_v1": round(best, 6), "lex_v1": round(lex_v1, 6),
            "margin_global": round(mg, 6), "margin_sentence": round(ms, 6),
            "spec_lex": round(spec, 6), "spec_n": n_spec,
            "spec_hit": n_hit,
        }


def v1_used(f, sem=0.70, lex=0.35) -> bool:
    return f["sem_v1"] >= sem or f["lex_v1"] >= lex


def write_jsonl(rows, path):
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(l) for l in fh if l.strip()]


def cmd_pairs(args) -> int:
    rows = build_pairs(args.logs, args.dataset, args.easy_per_trial)
    add_features(rows)
    write_jsonl(rows, args.out)
    kinds = defaultdict(int)
    for r in rows:
        kinds[r["kind"]] += 1
    print(f"{len(rows)} pairs -> {args.out}: {dict(kinds)}")
    # v1 false-positive rate on the negatives, by memory type.
    for kind in ("hard", "easy"):
        by_type = defaultdict(lambda: [0, 0])
        for r in rows:
            if r["kind"] == kind:
                by_type[r["memory_type"]][0] += v1_used(r["f"])
                by_type[r["memory_type"]][1] += 1
        tot = [sum(v[0] for v in by_type.values()),
               sum(v[1] for v in by_type.values())]
        print(f"v1 (0.70 / 0.35) FPR on {kind} negatives: "
              f"{tot[0]}/{tot[1]} = {tot[0] / max(tot[1], 1):.3f}; "
              + ", ".join(f"{t or '?'} {a}/{n} = {a / n:.3f}"
                          for t, (a, n) in sorted(by_type.items())))
    return 0


# ---------------------------------------------------------------------------
# Judge (GPT-5.4) and counterfactual
# ---------------------------------------------------------------------------
JUDGE_MODEL = "azure/gpt-5.4"

JUDGE_PROMPT = """You audit whether an AI assistant's response USED one \
specific memory from its context.

User query:
<<<{query}>>>

Assistant response:
<<<{response}>>>

TARGET memory:
<<<{target}>>>

OTHER memories that were also in the assistant's context:
{others}

Answer used=true ONLY if the response contains specific content (a fact, \
name, tool, number, plan, blocker, step or distinctive phrasing) that comes \
from the TARGET memory AND is not available from the user query or from any \
of the OTHER memories. Generic advice does not count. Content that also \
appears in one of the OTHER memories does not count. Be strict: when in \
doubt, answer false.

Return only JSON: {{"used": true or false, "evidence": "<short quote from \
the response, or empty>", "reason": "<one sentence>"}}"""

CF_PROMPT = """Two answers to the same user query were generated, one WITH \
a specific memory in the assistant's context (A) and one WITHOUT it (B); \
everything else was identical.

TARGET memory:
<<<{target}>>>

Answer A (with the memory):
<<<{a}>>>

Answer B (without the memory):
<<<{b}>>>

Does answer A contain content specific to the TARGET memory (a fact, name, \
tool, number, plan, blocker, step) that is ABSENT from answer B? Generic \
differences in wording do not count.

Return only JSON: {{"disappeared": true or false, "evidence": "<short quote \
from A, or empty>", "reason": "<one sentence>"}}"""


def _chat_json(model: str, prompt: str, retries: int = 3) -> Dict[str, Any]:
    import litellm

    last = None
    for _ in range(retries):
        try:
            resp = litellm.completion(
                model=model, messages=[{"role": "user", "content": prompt}],
                response_format={"type": "json_object"}, timeout=120)
            text = resp.choices[0].message.content or ""
            return json.loads(text[text.find("{"): text.rfind("}") + 1])
        except Exception as e:  # retry transient failures
            last = e
    raise RuntimeError(f"judge call failed: {last}")


def judge_pair(row: Dict[str, Any], model: str = JUDGE_MODEL
               ) -> Dict[str, Any]:
    others = row.get("injected_others") or []
    others_txt = "\n".join(f"[{i + 1}] <<<{o}>>>"
                           for i, o in enumerate(others)) or "(none)"
    out = _chat_json(model, JUDGE_PROMPT.format(
        query=row["query"], response=row["response"], target=row["text"],
        others=others_txt))
    return {"pair_id": row["pair_id"], "used": bool(out.get("used")),
            "evidence": out.get("evidence", ""),
            "reason": out.get("reason", ""), "judge": model}


def _parallel(fn, items, workers=8):
    from concurrent.futures import ThreadPoolExecutor, as_completed

    results = []
    with ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(fn, it): it for it in items}
        for f in as_completed(futs):
            try:
                results.append(f.result())
            except Exception as e:
                print(f"  failed: {e}", file=sys.stderr)
    return results


def cmd_judge(args) -> int:
    rows = [r for r in read_jsonl(args.pairs) if r["kind"] == "injected"]
    done = set()
    if os.path.exists(args.out):
        done = {r["pair_id"] for r in read_jsonl(args.out)}
    todo = [r for r in rows if r["pair_id"] not in done]
    print(f"{len(rows)} injected pairs, {len(done)} already judged, "
          f"{len(todo)} to judge")
    with open(args.out, "a", encoding="utf-8") as fh:
        for i in range(0, len(todo), 40):
            for res in _parallel(judge_pair, todo[i:i + 40], args.workers):
                fh.write(json.dumps(res, ensure_ascii=False) + "\n")
            fh.flush()
            print(f"  judged {min(i + 40, len(todo))}/{len(todo)}")
    return 0


def _drop_memory(block: str, text: str) -> Optional[str]:
    """The memory block without the ``- [ts] <text>`` entry for text."""
    idx = block.find(text)
    if idx < 0:
        return None
    start = block.rfind("\n- [", 0, idx) + 1
    end = idx + len(text)
    if end < len(block) and block[end] == "\n":
        end += 1
    return block[:start] + block[end:]


def _generate(messages, model="ollama/qwen2.5:7b") -> str:
    import litellm

    resp = litellm.completion(
        model=model, messages=messages, temperature=0.0,
        api_base="http://localhost:11434", num_ctx=16384, timeout=600)
    return resp.choices[0].message.content or ""


def cmd_counterfactual(args) -> int:
    rows = {r["pair_id"]: r for r in read_jsonl(args.pairs)}
    labels = {l["pair_id"]: l for l in read_jsonl(args.labels)}
    system = "".join(json.load(open(os.path.join(
        os.path.dirname(_ROOT), "Cerebrum", "cerebrum", "example",
        "agents", "assistant_agent", "config.json"))).get(
            "description", []))
    pool = [r for pid, r in rows.items()
            if r["kind"] == "injected" and pid in labels
            and r.get("block") and "qwen" in (r.get("model") or "")]
    rng = random.Random(args.seed)
    # Balance by judge label and memory type.
    strata = defaultdict(list)
    for r in pool:
        strata[(labels[r["pair_id"]]["used"], r["memory_type"])].append(r)
    picked: List[Dict[str, Any]] = []
    keys = sorted(strata)
    while len(picked) < args.n and any(strata.values()):
        for k in keys:
            if strata[k] and len(picked) < args.n:
                picked.append(strata[k].pop(rng.randrange(len(strata[k]))))
    done = set()
    if os.path.exists(args.out):
        done = {r["pair_id"] for r in read_jsonl(args.out)}

    def one(r):
        without = _drop_memory(r["block"], r["text"])
        if without is None:
            raise RuntimeError(f"{r['pair_id']}: memory not in block")
        msgs = [{"role": "system", "content": system},
                {"role": "user", "content": r["query"]}]
        a = _generate([{"role": "system", "content": r["block"]}] + msgs)
        b = _generate([{"role": "system", "content": without}] + msgs)
        out = _chat_json(JUDGE_MODEL, CF_PROMPT.format(
            target=r["text"], a=a, b=b))
        return {"pair_id": r["pair_id"],
                "disappeared": bool(out.get("disappeared")),
                "judge_used": labels[r["pair_id"]]["used"],
                "memory_type": r["memory_type"],
                "evidence": out.get("evidence", ""),
                "reason": out.get("reason", ""), "answer_with": a,
                "answer_without": b}

    todo = [r for r in picked if r["pair_id"] not in done]
    with open(args.out, "a", encoding="utf-8") as fh:
        for res in _parallel(one, todo, workers=1):
            fh.write(json.dumps(res, ensure_ascii=False) + "\n")
    res = read_jsonl(args.out)
    agree = sum(r["disappeared"] == r["judge_used"] for r in res)
    print(f"judge vs counterfactual: {agree}/{len(res)} agree")
    return 0


# ---------------------------------------------------------------------------
# Evaluate
# ---------------------------------------------------------------------------
RULES = {
    # name: (feature a, feature b, grid a, grid b); used = a>=ta OR b>=tb
    "v1": ("sem_v1", "lex_v1",
           [round(0.30 + 0.05 * i, 2) for i in range(15)] + [9.0],
           [round(0.05 * i, 2) for i in range(1, 21)] + [9.0]),
    "v2": ("margin_sentence", "spec_lex",
           [round(-0.10 + 0.025 * i, 3) for i in range(25)] + [9.0],
           [round(0.05 * i, 2) for i in range(1, 21)] + [9.0]),
    "v2_hits": ("margin_sentence", "spec_hit",
                [round(-0.10 + 0.025 * i, 3) for i in range(25)] + [9.0],
                [1, 2, 3, 4, 5, 6, 8, 10, 99]),
}


def _bal_acc(pos_hits, n_pos, neg_hits, n_neg):
    tpr = pos_hits / n_pos if n_pos else 0.0
    tnr = 1 - neg_hits / n_neg if n_neg else 0.0
    return (tpr + tnr) / 2


def fit_rule(rule, pos, neg):
    fa, fb, ga, gb = RULES[rule]
    best = None
    for ta in ga:
        for tb in gb:
            ph = sum(1 for r in pos if r["f"][fa] >= ta or r["f"][fb] >= tb)
            nh = sum(1 for r in neg if r["f"][fa] >= ta or r["f"][fb] >= tb)
            ba = _bal_acc(ph, len(pos), nh, len(neg))
            if best is None or ba > best[0] + 1e-12:
                best = (ba, ta, tb)
    return best


def apply_rule(rule, ta, tb, r):
    fa, fb, _, _ = RULES[rule]
    return r["f"][fa] >= ta or r["f"][fb] >= tb


def metrics(rule, ta, tb, pos, neg):
    from sklearn.metrics import roc_auc_score

    fa, fb, _, _ = RULES[rule]
    ph = sum(apply_rule(rule, ta, tb, r) for r in pos)
    nh = sum(apply_rule(rule, ta, tb, r) for r in neg)
    out = {"n_pos": len(pos), "n_neg": len(neg),
           "fnr": round(1 - ph / len(pos), 3) if pos else None,
           "fpr": round(nh / len(neg), 3) if neg else None,
           "bal_acc": round(_bal_acc(ph, len(pos), nh, len(neg)), 3)}
    if pos and neg:
        ys = [1] * len(pos) + [0] * len(neg)
        for f in (fa, fb):
            vals = [r["f"][f] for r in pos + neg]
            out[f"auc_{f}"] = round(roc_auc_score(ys, vals), 3)
    return out


def loo_pooled(rule, rows, users, mt):
    """Leave-one-user-out predictions pooled over folds: thresholds fit
    on the other users (positives vs hard negatives), applied to the
    held-out user. FPR / FNR against every negative kind."""
    from sklearn.metrics import roc_auc_score

    preds = []  # (row, predicted)
    for u in users:
        trf = [r for r in rows if r["memory_type"] == mt
               and r["user_key"] != u]
        p1 = [r for r in trf if r["y"]]
        n1 = [r for r in trf if r["kind"] == "hard"]
        if not p1 or not n1:
            continue
        _, a1, b1 = fit_rule(rule, p1, n1)
        for r in rows:
            if r["memory_type"] == mt and r["user_key"] == u:
                preds.append((r, apply_rule(rule, a1, b1, r)))
    pos = [p for r, p in preds if r["y"]]
    out = {"n_pos": len(pos),
           "fnr": round(1 - sum(pos) / len(pos), 3) if pos else None}
    for kind, sel in (("hard", lambda r: r["kind"] == "hard"),
                      ("easy", lambda r: r["kind"] == "easy"),
                      ("judged_unused",
                       lambda r: r["kind"] == "injected" and not r["y"])):
        neg = [p for r, p in preds if sel(r)]
        out[f"fpr_{kind}"] = (round(sum(neg) / len(neg), 3) if neg
                              else None)
        out[f"n_{kind}"] = len(neg)
        if pos and neg:
            out[f"bal_acc_{kind}"] = round(
                ((sum(pos) / len(pos)) + 1 - sum(neg) / len(neg)) / 2, 3)
    fa, fb, _, _ = RULES[rule]
    ys = [1 if r["y"] else 0 for r, _ in preds if r["y"] or
          r["kind"] == "hard"]
    if 0 < sum(ys) < len(ys):
        for f in (fa, fb):
            vals = [r["f"][f] for r, _ in preds
                    if r["y"] or r["kind"] == "hard"]
            out[f"auc_hard_{f}"] = round(roc_auc_score(ys, vals), 3)
    return out


def cmd_evaluate(args) -> int:
    rows = read_jsonl(args.pairs)
    labels = {l["pair_id"]: l["used"] for l in read_jsonl(args.labels)}
    for r in rows:
        if r["kind"] == "injected":
            r["y"] = labels.get(r["pair_id"])
        else:
            r["y"] = False
    rows = [r for r in rows if r["y"] is not None]
    users = sorted({r["user_key"] for r in rows})
    test_users = set(args.test_users.split(",")) if args.test_users \
        else {users[-1]}
    out: Dict[str, Any] = {"users": users, "test_users": sorted(test_users),
                           "rules": {}}
    types = sorted({r["memory_type"] for r in rows})
    for rule in RULES:
        res = {}
        for mt in types:
            tr = [r for r in rows if r["memory_type"] == mt
                  and r["user_key"] not in test_users]
            te = [r for r in rows if r["memory_type"] == mt
                  and r["user_key"] in test_users]
            pos_tr = [r for r in tr if r["y"]]
            neg_tr = [r for r in tr if not r["y"] and r["kind"] == "hard"]
            if not pos_tr or not neg_tr:
                continue
            ba, ta, tb = fit_rule(rule, pos_tr, neg_tr)
            pos_te = [r for r in te if r["y"]]
            res[mt] = {
                "thresholds": [ta, tb], "train_bal_acc": round(ba, 3),
                "test_vs_hard": metrics(rule, ta, tb, pos_te,
                                        [r for r in te if r["kind"] ==
                                         "hard"]),
                "test_vs_easy": metrics(rule, ta, tb, pos_te,
                                        [r for r in te if r["kind"] ==
                                         "easy"]),
                "test_vs_judged_unused": metrics(
                    rule, ta, tb, pos_te,
                    [r for r in te if r["kind"] == "injected"
                     and not r["y"]]),
            }
            # Leave-one-user-out on hard negatives.
            folds = []
            for u in users:
                trf = [r for r in rows if r["memory_type"] == mt
                       and r["user_key"] != u]
                tef = [r for r in rows if r["memory_type"] == mt
                       and r["user_key"] == u]
                p1 = [r for r in trf if r["y"]]
                n1 = [r for r in trf if r["kind"] == "hard"]
                p2 = [r for r in tef if r["y"]]
                n2 = [r for r in tef if r["kind"] == "hard"]
                if p1 and n1 and p2 and n2:
                    _, a1, b1 = fit_rule(rule, p1, n1)
                    folds.append(metrics(rule, a1, b1, p2, n2)["bal_acc"])
            res[mt]["loo_bal_acc"] = folds
            res[mt]["loo_pooled"] = loo_pooled(rule, rows, users, mt)
            all_mt = [r for r in rows if r["memory_type"] == mt]
            _, fa, fb = fit_rule(rule, [r for r in all_mt if r["y"]],
                                 [r for r in all_mt if r["kind"] == "hard"])
            res[mt]["final_thresholds"] = [fa, fb]
        out["rules"][rule] = res
    print(json.dumps(out, indent=1))
    if args.out:
        with open(args.out, "w") as fh:
            json.dump(out, fh, indent=1)
    return 0


def relabel_events(events: List[Dict[str, Any]], labeler,
                   dataset_path: str = DEFAULT_DATASET
                   ) -> List[Dict[str, Any]]:
    """The events with every usage event recomputed by ``labeler`` (the
    trial's injected memories, its candidates as context, the dataset
    query). Trials with injections but no usage event get one."""
    from aios.memory.memory_formatter import format_memory

    with open(dataset_path, encoding="utf-8") as fh:
        ds = json.load(fh)
    users = {u["user_key"]: u for u in ds["users"]}
    keys = sorted(users, key=len, reverse=True)
    mtype: Dict[str, str] = {}
    for e in events:
        if e.get("event") == "write" and e.get("memory_id"):
            mtype.setdefault(e["memory_id"], e.get("memory_type") or "")
    by_trial = defaultdict(dict)
    order: Dict[str, List[int]] = defaultdict(list)
    for e in events:
        tid = e.get("trial_id")
        if tid is None or e.get("event") not in (
                "retrieval", "injection", "response"):
            continue
        by_trial[(e.get("run_id"), str(tid))][e["event"]] = e
        if e["event"] == "retrieval":
            order[e.get("user_id")].append(int(tid))
    new_usage = {}
    for (run, tid), evs in by_trial.items():
        inj = evs.get("injection")
        resp = evs.get("response")
        if not inj or not resp or not inj.get("injected"):
            continue
        uid = inj.get("user_id")
        ukey = _user_key(uid, keys)
        idx = sorted(order[uid]).index(int(tid)) if uid in order else 0
        query = (users[ukey]["interactions"][idx]["follow_up_query"]
                 if ukey else None)
        cands = [{"memory_id": c.get("id"),
                  "text": format_memory(c.get("text") or "", {
                      "memory_type": mtype.get(c.get("id"), "")})}
                 for c in (evs.get("retrieval") or {}).get(
                     "candidates") or []]
        injected = [{"memory_id": i["id"], "text": i.get("text") or "",
                     "memory_type": mtype.get(i["id"], "")}
                    for i in inj["injected"]]
        labels = labeler.label_trial(injected, resp.get("response_text"),
                                     context=cands, query_text=query)
        new_usage[(run, tid)] = {
            "event": "usage", "ts": resp.get("ts"), "run_id": run,
            "trial_id": tid, "user_id": uid,
            "llm_core": resp.get("llm_core"),
            "labels": [{"memory_id": lb.memory_id,
                        "semantic": lb.semantic, "lexical": lb.lexical,
                        "used": lb.used, "margin": lb.margin,
                        "specific_lexical": lb.specific_lexical}
                       for lb in labels],
            "semantic_threshold": labeler.semantic_threshold,
            "lexical_threshold": labeler.lexical_threshold,
            "labeler_version": labeler.version,
        }
    out = []
    for e in events:
        if e.get("event") == "usage":
            continue
        out.append(e)
        if e.get("event") == "response":
            u = new_usage.get((e.get("run_id"), str(e.get("trial_id"))))
            if u:
                out.append(u)
    return out


def cmd_relabel(args) -> int:
    import yaml
    from aios.memory.learner.fast_loop import read_episode_log
    from aios.memory.learner.usage import UsageLabeler
    from aios.memory.manager import MemoryManager

    with open(args.config) as fh:
        mem = yaml.safe_load(fh)["memory"]
    lab = UsageLabeler.from_config(
        mem, model_getter=MemoryManager._get_redundancy_model)
    events = relabel_events(read_episode_log(args.log), lab, args.dataset)
    write_jsonl(events, args.out)
    labels = [l for e in events if e.get("event") == "usage"
              for l in e["labels"]]
    print(f"{args.out}: {sum(l['used'] for l in labels)} / {len(labels)} "
          f"injected memories labeled used ({lab.version})")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pairs")
    p.add_argument("logs", nargs="+")
    p.add_argument("--out", required=True)
    p.add_argument("--dataset", default=DEFAULT_DATASET)
    p.add_argument("--easy-per-trial", type=int, default=3)
    j = sub.add_parser("judge")
    j.add_argument("--pairs", required=True)
    j.add_argument("--out", required=True)
    j.add_argument("--workers", type=int, default=8)
    c = sub.add_parser("counterfactual")
    c.add_argument("--pairs", required=True)
    c.add_argument("--labels", required=True)
    c.add_argument("--out", required=True)
    c.add_argument("--n", type=int, default=50)
    c.add_argument("--seed", type=int, default=15)
    e = sub.add_parser("evaluate")
    e.add_argument("--pairs", required=True)
    e.add_argument("--labels", required=True)
    e.add_argument("--test-users", default=None)
    e.add_argument("--out", default=None)
    rl = sub.add_parser("relabel")
    rl.add_argument("log")
    rl.add_argument("--out", required=True)
    rl.add_argument("--dataset", default=DEFAULT_DATASET)
    rl.add_argument("--config", default=os.path.join(
        _ROOT, "aios", "config", "config.yaml.example"))
    args = ap.parse_args(argv)
    if args.cmd == "relabel":
        return cmd_relabel(args)
    if args.cmd == "pairs":
        return cmd_pairs(args)
    if args.cmd == "judge":
        return cmd_judge(args)
    if args.cmd == "counterfactual":
        return cmd_counterfactual(args)
    if args.cmd == "evaluate":
        return cmd_evaluate(args)
    return 2


if __name__ == "__main__":
    sys.exit(main())

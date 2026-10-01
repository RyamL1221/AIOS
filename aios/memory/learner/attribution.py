"""Miss attribution (Subtask 11) — where was each missing fact lost?

The missing-fact judge (Cerebrum) tells us which known facts about the
user were relevant to the query but absent from the response. This module
attributes each such fact to the FIRST stage in the memory pipeline where
it was lost, so the learner gets a signal it can use to loosen gates (not
only tighten them).

Attribution order (first match wins):

1. ``injected_unused`` — the fact matches a memory that WAS injected into
   the prompt, yet the response still missed it (a model-side miss, not a
   gate miss).
2. ``injection_gate`` — the fact matches a retrieval CANDIDATE that was
   NOT injected (dropped by the redundancy gate or the injection limit /
   token budget).
3. ``retrieval_gate`` — the fact matches a retrieved candidate the
   similarity gate dropped (not in the kept set). In this episode schema
   the retrieval event's ``candidates`` are what the provider returned
   and ``kept_ids`` are what survived the similarity gate, so a candidate
   whose id is not in ``kept_ids`` and was not injected lands here.
4. ``retrieval_miss`` — the fact matches a STORED memory (a prior write
   this user committed) that was not among this trial's retrieval
   candidates at all (retrieval never surfaced it).
5. ``write_gate`` — the fact matches a REJECTED write (a candidate the
   novelty add-gate refused). The write event carries the rejected text
   (Subtask 11).
6. ``never_written`` — no match anywhere; the fact was never captured.

Matching reuses the usage labeler's semantic + lexical scoring at its
validated thresholds (``memory.usage_labeler.{semantic,lexical}_threshold``,
default 0.70 / 0.35). A fact "matches" a text when
``semantic >= u_sem OR lexical >= u_lex`` — the same rule the labeler uses
for "used". The matched memory id and the score are recorded as evidence.

This is a PURE function (no I/O, no logger-into-request-path). The online
subscriber and the offline fold tool both call :func:`attribute_misses`.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

# Attribution categories, in match-priority order.
CAT_INJECTED_UNUSED = "injected_unused"
CAT_INJECTION_GATE = "injection_gate"
CAT_RETRIEVAL_GATE = "retrieval_gate"
CAT_RETRIEVAL_MISS = "retrieval_miss"
CAT_WRITE_GATE = "write_gate"
CAT_NEVER_WRITTEN = "never_written"

ATTRIBUTION_CATEGORIES = (
    CAT_INJECTED_UNUSED,
    CAT_INJECTION_GATE,
    CAT_RETRIEVAL_GATE,
    CAT_RETRIEVAL_MISS,
    CAT_WRITE_GATE,
    CAT_NEVER_WRITTEN,
)


@dataclass
class MissAttribution:
    """One missing fact attributed to a loss category, with evidence."""

    fact_id: str
    fact_text: str
    fact_category: Optional[str]  # the Cerebrum fact category (profile_*/task_*)
    attribution: str              # one of ATTRIBUTION_CATEGORIES
    matched_memory_id: Optional[str] = None
    match_score: Optional[float] = None  # the max(sem,lex) of the match

    def to_event(self) -> Dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "fact_text": self.fact_text,
            "fact_category": self.fact_category,
            "attribution": self.attribution,
            "matched_memory_id": self.matched_memory_id,
            "match_score": self.match_score,
        }


# A scorer takes (fact_text, candidate_text) and returns
# (semantic, lexical). Default uses the shared usage labeler.
Scorer = Callable[[str, str], Tuple[float, float]]


def _default_scorer_factory(
    semantic_threshold: float, lexical_threshold: float
) -> Tuple[Scorer, float, float]:
    """Build the default fact↔text scorer from the usage labeler.

    The usage labeler scores (memory_text vs response). We reuse it by
    treating the FACT as the "memory" and the candidate text as the
    "response": label_trial([{text: fact}], candidate_text) → one label
    whose semantic/lexical are exactly the pair scores we want.
    """
    from aios.memory.learner.usage import UsageLabeler
    from aios.memory.manager import MemoryManager

    labeler = UsageLabeler(
        model_getter=MemoryManager._get_redundancy_model,
        semantic_threshold=semantic_threshold,
        lexical_threshold=lexical_threshold,
    )

    def _score(fact_text: str, candidate_text: str) -> Tuple[float, float]:
        if not (fact_text or "").strip() or not (candidate_text or "").strip():
            return (0.0, 0.0)
        labels = labeler.label_trial(
            [{"memory_id": "fact", "text": fact_text}], candidate_text)
        if not labels:
            return (0.0, 0.0)
        return (labels[0].semantic, labels[0].lexical)

    return _score, semantic_threshold, lexical_threshold


def _resolve_thresholds(
    semantic_threshold: Optional[float],
    lexical_threshold: Optional[float],
) -> Tuple[float, float]:
    """Resolve the usage-labeler thresholds (validated config defaults)."""
    if semantic_threshold is not None and lexical_threshold is not None:
        return (float(semantic_threshold), float(lexical_threshold))
    sem, lex = 0.70, 0.35  # validated Subtask-10 defaults
    try:
        from aios.config.config_manager import config as _cfg
        ul = (_cfg.config.get("memory", {}) or {}).get(
            "usage_labeler", {}) or {}
        sem = float(ul.get("semantic_threshold", sem))
        lex = float(ul.get("lexical_threshold", lex))
    except Exception:
        pass
    return (sem if semantic_threshold is None else float(semantic_threshold),
            lex if lexical_threshold is None else float(lexical_threshold))


# --------------------------------------------------------------------------
# Event extraction helpers (pure)
# --------------------------------------------------------------------------
def _norm_tid(tid: Any) -> Optional[str]:
    return None if tid is None else str(tid)


def _injected_from_events(trial_events: List[Dict[str, Any]]):
    """[(memory_id, text)] from the trial's injection event(s)."""
    out = []
    for e in trial_events:
        if e.get("event") != "injection":
            continue
        for m in e.get("injected") or []:
            if isinstance(m, dict):
                out.append((m.get("id"), m.get("text", "") or ""))
    return out


def _candidates_from_events(trial_events: List[Dict[str, Any]]):
    """[(id, text)] + the kept_ids set from the retrieval event(s)."""
    cands = []
    kept: set = set()
    for e in trial_events:
        if e.get("event") != "retrieval":
            continue
        for c in e.get("candidates") or []:
            if isinstance(c, dict):
                cands.append((c.get("id"), c.get("text", "") or ""))
        for k in e.get("kept_ids") or []:
            kept.add(k)
    return cands, kept


def _rejected_writes(trial_events: List[Dict[str, Any]],
                     prior_write_events: List[Dict[str, Any]]):
    """[(memory_id, text)] of REJECTED writes (this trial + prior)."""
    out = []
    for e in list(prior_write_events) + list(trial_events):
        if e.get("event") != "write":
            continue
        if e.get("decision") == "reject":
            out.append((e.get("memory_id"),
                        e.get("memory_text", "") or ""))
    return out


def _stored_memories(prior_write_events: List[Dict[str, Any]],
                     trial_events: List[Dict[str, Any]]):
    """[(memory_id, text)] of ADMITTED writes (the user's stored set) —
    from prior writes and this trial's admits."""
    out = []
    for e in list(prior_write_events) + list(trial_events):
        if e.get("event") != "write":
            continue
        if e.get("decision") == "admit":
            out.append((e.get("memory_id"),
                        e.get("memory_text", "") or ""))
    return out


# --------------------------------------------------------------------------
# Core attribution
# --------------------------------------------------------------------------
def _best_match(fact_text: str, items, scorer: Scorer,
                u_sem: float, u_lex: float):
    """Return (memory_id, score) of the first item whose text matches the
    fact (semantic >= u_sem OR lexical >= u_lex), choosing the highest
    max(sem,lex) among matches. Returns None when nothing matches."""
    best = None
    for mem_id, text in items:
        sem, lex = scorer(fact_text, text)
        if sem >= u_sem or lex >= u_lex:
            score = max(sem, lex)
            if best is None or score > best[1]:
                best = (mem_id, score)
    return best


def attribute_misses(
    trial_events: List[Dict[str, Any]],
    prior_write_events: List[Dict[str, Any]],
    missing_facts: List[Dict[str, Any]],
    *,
    scorer: Optional[Scorer] = None,
    semantic_threshold: Optional[float] = None,
    lexical_threshold: Optional[float] = None,
) -> List[MissAttribution]:
    """Attribute each missing fact to the first matching loss category.

    Args:
        trial_events: this trial's episode events (write/retrieval/
            injection/response/reward/...).
        prior_write_events: write events for the SAME user from earlier
            trials (the accumulated stored set + prior rejects).
        missing_facts: list of ``{fact_id, text, category}`` (as sent in
            the reward event's ``missing_facts``).
        scorer: optional (fact_text, cand_text)->(sem,lex) override (for
            tests). Defaults to the usage-labeler-backed scorer.
        semantic_threshold / lexical_threshold: optional overrides;
            default to the validated usage-labeler config values.

    Returns:
        One :class:`MissAttribution` per missing fact, in input order.
    """
    u_sem, u_lex = _resolve_thresholds(semantic_threshold, lexical_threshold)
    if scorer is None:
        scorer, u_sem, u_lex = _default_scorer_factory(u_sem, u_lex)

    injected = _injected_from_events(trial_events)
    injected_ids = {mid for mid, _ in injected}
    candidates, kept_ids = _candidates_from_events(trial_events)
    # Split the non-injected candidates into two DISJOINT buckets so the
    # injection_gate / retrieval_gate ladder steps don't overlap:
    #   injection_gate — SURVIVED the similarity gate (id in kept_ids) but
    #     was still not injected (dropped by the redundancy gate or the
    #     max_memories / token-budget limit).
    #   retrieval_gate — the similarity gate DROPPED it (id not in
    #     kept_ids) and it was not injected.
    # When kept_ids is empty (none/native modes don't record a kept set),
    # every non-injected candidate falls to retrieval_gate — matching the
    # fact that no similarity gate ran to "keep" anything, so these are
    # retrieval-side losses, not redundancy/limit losses.
    cand_injection_gate = [
        (mid, txt) for mid, txt in candidates
        if mid not in injected_ids and mid in kept_ids
    ]
    cand_dropped_by_sim = [
        (mid, txt) for mid, txt in candidates
        if mid not in injected_ids and mid not in kept_ids
    ]
    cand_ids = {mid for mid, _ in candidates}
    stored = _stored_memories(prior_write_events, trial_events)
    stored_not_candidate = [
        (mid, txt) for mid, txt in stored if mid not in cand_ids
    ]
    rejected = _rejected_writes(trial_events, prior_write_events)

    results: List[MissAttribution] = []
    for fact in missing_facts:
        fid = fact.get("fact_id")
        ftext = fact.get("text", "") or ""
        fcat = fact.get("category")
        ladder = [
            (CAT_INJECTED_UNUSED, injected),
            (CAT_INJECTION_GATE, cand_injection_gate),
            (CAT_RETRIEVAL_GATE, cand_dropped_by_sim),
            (CAT_RETRIEVAL_MISS, stored_not_candidate),
            (CAT_WRITE_GATE, rejected),
        ]
        attributed = None
        for category, items in ladder:
            match = _best_match(ftext, items, scorer, u_sem, u_lex)
            if match is not None:
                attributed = MissAttribution(
                    fact_id=fid, fact_text=ftext, fact_category=fcat,
                    attribution=category,
                    matched_memory_id=match[0],
                    match_score=round(match[1], 6),
                )
                break
        if attributed is None:
            attributed = MissAttribution(
                fact_id=fid, fact_text=ftext, fact_category=fcat,
                attribution=CAT_NEVER_WRITTEN,
            )
        results.append(attributed)
    return results

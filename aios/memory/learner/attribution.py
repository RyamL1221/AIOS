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
   (Subtask 11). When that text was kept in the shadow store (Subtask
   12) the matched id is ``shadow:<shadow_id>``; otherwise it is null. A
   probation memory that EXPIRED (a ``tier`` event with
   ``action="expire"``) is no longer stored, so it is matched here too,
   under its shadow id.
6. ``never_written`` — no match anywhere; the fact was never captured.

Matching reuses the usage labeler's semantic + lexical scoring at its
validated thresholds (``memory.usage_labeler.{semantic,lexical}_threshold``,
default 0.70 / 0.35). A fact "matches" a text when
``semantic >= u_sem OR lexical >= u_lex`` — the same rule the labeler uses
for "used". The matched memory id and the score are recorded as evidence.

VALUE matching (Subtask 11 follow-up). The fact text is a templated
sentence ("The user prefers the tool Jira.") while a stored profile memory
is raw JSON, so the sentence's lexical overlap is diluted by the template
words and a fact whose value IS stored still fell through to
``never_written``. When a fact carries a ``value`` (the bare value, e.g.
"Jira"), a candidate ALSO matches if the value appears in its text:
case-insensitive, as a whole word for a single-word value (so "Git" does
not match "GitHub") or as an exact substring for a multi-word value.
Values shorter than ``_MIN_VALUE_CHARS`` are not value-matched (a
whole-word "Go" or "C" hits ordinary prose). Which rule matched
(``semantic`` / ``lexical`` / ``value``) is recorded as ``match_rule``.

CONVERSATION candidates are not matched lexically. A conversation memory
stores the user's query verbatim ("...what next step should I take?"),
which shares the fact TEMPLATE's own words ("The user's next step is:
...") — enough to clear the lexical threshold without the memory saying
anything about the fact. Against a conversation memory a fact must match
semantically or by value.

This is a PURE function (no I/O, no logger-into-request-path). The online
subscriber and the offline fold tool both call :func:`attribute_misses`.
"""
from __future__ import annotations

import re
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

# Which rule produced a match (the ``match_rule`` evidence field).
RULE_SEMANTIC = "semantic"
RULE_LEXICAL = "lexical"
RULE_VALUE = "value"
MATCH_RULES = (RULE_SEMANTIC, RULE_LEXICAL, RULE_VALUE)

# Values shorter than this are not value-matched.
_MIN_VALUE_CHARS = 3

# Cerebrum's fact templates (benchmarks/shared_memory/facts.py) as
# (prefix, suffix) per category — used ONLY to recover the bare value
# offline for logs written before the payload carried ``value``.
_FACT_TEMPLATES: Dict[str, Tuple[str, str]] = {
    "profile_name": ("The user's name is ", "."),
    "profile_tool": ("The user prefers the tool ", "."),
    "profile_language": (
        "The user's preferred programming language is ", "."),
    "profile_style": ("The user prefers a ", " response style."),
    "task_project": ("The user's current project is ", "."),
    "task_experiment": ("The user's active experiment is ", "."),
    "task_blocker": ("The user is blocked by: ", ""),
    "task_next_step": ("The user's next step is: ", ""),
}


def derive_fact_value(fact_text: Optional[str],
                      category: Optional[str]) -> Optional[str]:
    """Recover a fact's bare value from its templated text (offline use,
    for logs whose ``missing_facts`` predate the ``value`` field).

    Returns ``None`` when the category has no template or the text does
    not fit it.
    """
    template = _FACT_TEMPLATES.get(category or "")
    text = (fact_text or "").strip()
    if template is None or not text:
        return None
    prefix, suffix = template
    if not text.startswith(prefix) or not text.endswith(suffix):
        return None
    value = text[len(prefix):len(text) - len(suffix)].strip()
    return value or None


def value_in_text(value: Optional[str], text: Optional[str]) -> bool:
    """True when ``value`` appears in ``text`` (case-insensitive): as a
    whole word for a single-word value, as an exact substring for a
    multi-word value. Whitespace runs are collapsed on both sides."""
    v = " ".join((value or "").split()).casefold()
    t = " ".join((text or "").split()).casefold()
    if len(v) < _MIN_VALUE_CHARS or not t:
        return False
    if " " in v:
        return v in t
    return re.search(
        r"(?<![0-9a-z_])" + re.escape(v) + r"(?![0-9a-z_])", t
    ) is not None


@dataclass
class MissAttribution:
    """One missing fact attributed to a loss category, with evidence."""

    fact_id: str
    fact_text: str
    fact_category: Optional[str]  # the Cerebrum fact category (profile_*/task_*)
    attribution: str              # one of ATTRIBUTION_CATEGORIES
    matched_memory_id: Optional[str] = None
    match_score: Optional[float] = None  # the max(sem,lex) of the match
    match_rule: Optional[str] = None     # one of MATCH_RULES
    fact_value: Optional[str] = None     # the bare value, when known
    # The matched candidate's text (for a write_gate match, the rejected
    # write's text — its memory_id is null). Analysis only; NOT in the
    # miss event.
    matched_text: Optional[str] = None

    def to_event(self) -> Dict[str, Any]:
        return {
            "fact_id": self.fact_id,
            "fact_text": self.fact_text,
            "fact_category": self.fact_category,
            "attribution": self.attribution,
            "matched_memory_id": self.matched_memory_id,
            "match_score": self.match_score,
            "match_rule": self.match_rule,
            "fact_value": self.fact_value,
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
    """[(id, text)] + the ids that survived the SIMILARITY gate.

    The retrieval event's ``kept_ids`` are taken after both retrieve
    gates (similarity, then redundancy), so a redundancy drop is not in
    them. It did pass the similarity gate: the injection event's
    ``redundancy_drops`` add it back (Subtask 14; before, a fact lost to
    the redundancy gate was attributed ``retrieval_gate``).
    """
    cands = []
    kept: set = set()
    for e in trial_events:
        if e.get("event") == "injection":
            for d in e.get("redundancy_drops") or []:
                if isinstance(d, dict) and d.get("dropped_id"):
                    kept.add(d["dropped_id"])
            continue
        if e.get("event") != "retrieval":
            continue
        for c in e.get("candidates") or []:
            if isinstance(c, dict):
                cands.append((c.get("id"), c.get("text", "") or ""))
        for k in e.get("kept_ids") or []:
            kept.add(k)
    return cands, kept


SHADOW_ID_PREFIX = "shadow:"


def _expired_ids(trial_events: List[Dict[str, Any]],
                 prior_write_events: List[Dict[str, Any]]) -> Dict[str, Any]:
    """{memory_id: shadow_id} for probation memories that expired, from
    the ``tier`` events in view."""
    out: Dict[str, Any] = {}
    for e in list(prior_write_events) + list(trial_events):
        if e.get("event") == "tier" and e.get("action") == "expire" and (
                e.get("memory_id")):
            out[e["memory_id"]] = e.get("shadow_id")
    return out


def _shadow_ref(shadow_id) -> Optional[str]:
    return f"{SHADOW_ID_PREFIX}{shadow_id}" if shadow_id else None


def _rejected_writes(trial_events: List[Dict[str, Any]],
                     prior_write_events: List[Dict[str, Any]]):
    """[(id, text)] of writes that are NOT in the store: rejected writes
    (this trial + prior) and probation memories that expired. The id is
    ``shadow:<shadow_id>`` when the text is in the shadow store, else the
    write's own (null) memory_id."""
    expired = _expired_ids(trial_events, prior_write_events)
    out = []
    for e in list(prior_write_events) + list(trial_events):
        if e.get("event") != "write":
            continue
        text = e.get("memory_text", "") or ""
        if e.get("decision") == "reject":
            out.append((_shadow_ref(e.get("shadow_id"))
                        or e.get("memory_id"), text))
        elif e.get("memory_id") in expired:
            out.append((_shadow_ref(expired[e["memory_id"]])
                        or e.get("memory_id"), text))
    return out


def _stored_memories(prior_write_events: List[Dict[str, Any]],
                     trial_events: List[Dict[str, Any]]):
    """[(memory_id, text)] of the user's stored set — admitted writes
    from prior trials and this one, minus probation memories that have
    since expired (deleted from the store). A memory updated in place
    (``decision="update"``, Subtask 13) is listed once, with its LATEST
    text."""
    expired = _expired_ids(trial_events, prior_write_events)
    latest: Dict[Any, str] = {}
    for e in list(prior_write_events) + list(trial_events):
        if e.get("event") != "write":
            continue
        memory_id = e.get("memory_id")
        if e.get("decision") not in ("admit", "update") or (
                memory_id in expired):
            continue
        # dicts keep first-insertion order, so an update keeps the
        # memory's original position.
        latest[memory_id] = e.get("memory_text", "") or ""
    return list(latest.items())


# --------------------------------------------------------------------------
# Core attribution
# --------------------------------------------------------------------------
def _conversation_predicate(trial_events: List[Dict[str, Any]],
                            prior_write_events: List[Dict[str, Any]]):
    """Build ``is_conversation(memory_id, text)`` from the write events
    (``memory_type == "conversation"``, by id, or by text for rejected
    writes, whose id is null). A candidate with no write event in view is
    recognized by the ConversationExtractor's stored shape
    ("User: ...\nAssistant: ...")."""
    conv_ids, conv_texts = set(), set()
    for e in list(prior_write_events) + list(trial_events):
        if e.get("event") == "write" and (
                e.get("memory_type") == "conversation"):
            if e.get("memory_id"):
                conv_ids.add(e.get("memory_id"))
            if e.get("memory_text"):
                conv_texts.add(e.get("memory_text"))

    def is_conversation(mem_id, text) -> bool:
        if (mem_id is not None and mem_id in conv_ids) or text in conv_texts:
            return True
        text = text or ""
        return text.startswith("User: ") and "\nAssistant: " in text

    return is_conversation


def _best_match(fact_text: str, items, scorer: Scorer,
                u_sem: float, u_lex: float,
                fact_value: Optional[str] = None,
                is_conversation=None):
    """Return (memory_id, score, rule, text) of the best item matching the
    fact, or None when nothing matches.

    An item matches on the SENTENCE (semantic >= u_sem OR lexical >=
    u_lex) or, when the fact has a value, on the VALUE (see
    :func:`value_in_text`). The lexical half of the sentence rule is NOT
    applied to conversation memories (``is_conversation(id, text)``) —
    see the module docstring. ``score`` is always max(sem,lex) of the
    fact sentence against the item. Sentence matches outrank value-only
    matches; within each, the highest score wins."""
    best = None
    best_key = None
    for mem_id, text in items:
        sem, lex = scorer(fact_text, text)
        score = max(sem, lex)
        lex_ok = lex >= u_lex and not (
            is_conversation is not None and is_conversation(mem_id, text))
        if sem >= u_sem and (sem >= lex or not lex_ok):
            rule = RULE_SEMANTIC
        elif lex_ok:
            rule = RULE_LEXICAL
        elif sem >= u_sem:
            rule = RULE_SEMANTIC
        elif value_in_text(fact_value, text):
            rule = RULE_VALUE
        else:
            continue
        key = (rule != RULE_VALUE, score)
        if best is None or key > best_key:
            best, best_key = (mem_id, score, rule, text), key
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
        missing_facts: list of ``{fact_id, text, category, value}`` (as
            sent in the reward event's ``missing_facts``). ``value`` is
            optional; without it only the sentence rules apply.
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
    #   injection_gate — SURVIVED the similarity gate (id in kept_ids,
    #     which includes redundancy drops) but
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
    is_conversation = _conversation_predicate(
        trial_events, prior_write_events)

    results: List[MissAttribution] = []
    for fact in missing_facts:
        fid = fact.get("fact_id")
        ftext = fact.get("text", "") or ""
        fcat = fact.get("category")
        fvalue = fact.get("value") or None
        ladder = [
            (CAT_INJECTED_UNUSED, injected),
            (CAT_INJECTION_GATE, cand_injection_gate),
            (CAT_RETRIEVAL_GATE, cand_dropped_by_sim),
            (CAT_RETRIEVAL_MISS, stored_not_candidate),
            (CAT_WRITE_GATE, rejected),
        ]
        attributed = None
        for category, items in ladder:
            match = _best_match(ftext, items, scorer, u_sem, u_lex,
                                fact_value=fvalue,
                                is_conversation=is_conversation)
            if match is not None:
                attributed = MissAttribution(
                    fact_id=fid, fact_text=ftext, fact_category=fcat,
                    attribution=category,
                    matched_memory_id=match[0],
                    match_score=round(match[1], 6),
                    match_rule=match[2],
                    fact_value=fvalue,
                    matched_text=match[3],
                )
                break
        if attributed is None:
            attributed = MissAttribution(
                fact_id=fid, fact_text=ftext, fact_category=fcat,
                attribution=CAT_NEVER_WRITTEN, fact_value=fvalue,
            )
        results.append(attributed)
    return results

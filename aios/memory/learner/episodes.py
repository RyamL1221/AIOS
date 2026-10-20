"""Run-scoped episode logging + per-source token accounting (Subtask 8).

An append-only, event-sourced JSONL log of everything the learner and
the evaluation need about each trial, written to
``logs/episodes/<run_id>.jsonl`` — SEPARATE from ``kernel.log`` (which is
overwritten on restart). One line per event; events for a trial arrive
at different times (the ConversationExtractor writes after the response,
the reward arrives after judging), so records are NOT assembled at write
time — a downstream fold (``scripts/episodes.py``) reconstructs per-trial
rows from the event stream.

TOKEN-ACCOUNTING CONVENTION (authoritative; later subtasks follow this):

* PRIMARY metric = **logical tokens**, counted with ONE fixed tokenizer
  (``tiktoken`` ``cl100k_base``) via :func:`count_tokens`. Applied to:
  - the injected memory block,
  - native Mem0 extraction prompts (the full prompt text),
  - any future kernel-side memory LLM calls (fact typing, consolidation,
    hot-set summarization).
  A single fixed tokenizer makes token cost comparable across models and
  providers regardless of each backend's own tokenizer.
* SECONDARY metric = **provider-reported usage** (prompt/completion/total
  tokens as the backend reported them), recorded ALONGSIDE the primary
  count for every call that has it (e.g. ``response`` provider usage,
  native extraction provider usage).
* EXCLUDED from system cost: the judge and harness-side synthetic data
  generation — those are EVALUATION costs, not system costs, and are
  never counted here.

Event types (``event`` field): ``write``, ``retrieval``,
``injection``, ``response``, ``reward``, ``store_count``, plus ``usage``
(Subtask 9), ``miss`` (Subtask 11) and ``tier`` (Subtask 12). Every event
carries the common envelope: ``run_id``, ``trial_id``, ``user_id``,
``llm_core``, ``event``, ``ts`` (epoch seconds). ``trial_id`` is always
written as a string (``None`` stays ``None``), whatever type the caller
passed.

Reliability contract: writes are thread-safe (one lock per logger),
flushed per event, and NEVER raise into the request path — any failure
is logged at WARNING (to the ``episode_log`` logger, which is NOT under
the ``aios.*`` tree the golden tests capture) and swallowed.

In-process subscriber hook: :meth:`EpisodeLogger.subscribe` registers a
callback invoked with each event dict (best-effort). Subtask 12 consumes
events this way; there are no subscribers in Subtask 8.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional

# Internal-warning logger. Deliberately NOT under the ``aios.*`` tree:
# the gate-policy golden test captures every ``aios.*`` record, and a
# new episode-logging warning there would break byte-for-byte log
# equivalence. Episode EVENTS go to JSONL, not to this logger.
logger = logging.getLogger("episode_log")


# --------------------------------------------------------------------------
# Fixed-tokenizer token counting (PRIMARY metric)
# --------------------------------------------------------------------------
_ENCODER = None
_ENCODER_LOCK = threading.Lock()


def _get_encoder():
    """Lazily construct and cache the fixed ``cl100k_base`` encoder."""
    global _ENCODER
    if _ENCODER is None:
        with _ENCODER_LOCK:
            if _ENCODER is None:
                import tiktoken

                _ENCODER = tiktoken.get_encoding("cl100k_base")
    return _ENCODER


def count_tokens(text: Optional[str]) -> int:
    """Logical token count of ``text`` under the fixed ``cl100k_base``
    tokenizer (the PRIMARY token metric — see the module docstring).

    Returns 0 for ``None``/empty. Never raises: on any tokenizer error
    it falls back to a rough ~4-chars/token estimate so a token count is
    always produced (the episode log stays a best-effort accountant).
    """
    if not text:
        return 0
    try:
        return len(_get_encoder().encode(text))
    except Exception:  # pragma: no cover - defensive
        return max(1, len(text) // 4)


# --------------------------------------------------------------------------
# Episode logger
# --------------------------------------------------------------------------
_COMMON_KEYS = ("run_id", "trial_id", "user_id", "llm_core")

# Kernel per-process run id fallback: generated once, used when a request
# carries no run_id (with a one-time WARNING). Import-time so every
# logger instance in the process shares it.
import uuid as _uuid

_KERNEL_RUN_ID = f"kernel-{_uuid.uuid4().hex[:12]}"


class EpisodeLogger:
    """Append-only JSONL episode logger for one process.

    One file per ``run_id`` under ``dir`` (default ``logs/episodes``).
    A file handle + lock is cached per run_id, so concurrent events for
    the same run serialize cleanly (no interleaved lines) and events for
    different runs go to different files.
    """

    def __init__(
        self,
        directory: str = "logs/episodes",
        enabled: bool = True,
    ) -> None:
        self._dir = directory
        self._enabled = enabled
        self._lock = threading.Lock()
        # run_id -> open file handle (append mode, line-buffered)
        self._handles: Dict[str, Any] = {}
        self._subscribers: List[Callable[[Dict[str, Any]], None]] = []
        self._warned_missing_run_id = False

    # ------------------------------------------------------------------
    # Config / lifecycle
    # ------------------------------------------------------------------
    @classmethod
    def from_config(cls, memory_config: Dict[str, Any]) -> "EpisodeLogger":
        """Build from the ``memory.episode_log`` config block.

        Keys: ``enabled`` (default True), ``dir`` (default
        ``logs/episodes``). Missing block → enabled with defaults.
        """
        cfg = (memory_config or {}).get("episode_log", {}) or {}
        enabled = bool(cfg.get("enabled", True))
        directory = cfg.get("dir", "logs/episodes")
        return cls(directory=directory, enabled=enabled)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def subscribe(
        self, callback: Callable[[Dict[str, Any]], None]
    ) -> None:
        """Register an in-process subscriber invoked with each event dict.

        Best-effort: a subscriber that raises is logged and skipped; it
        never affects the JSONL write or the request path. Subtask 12
        consumes events this way (no subscribers in Subtask 8).
        """
        with self._lock:
            self._subscribers.append(callback)

    def close(self) -> None:
        with self._lock:
            for handle in self._handles.values():
                try:
                    handle.close()
                except Exception:  # pragma: no cover - defensive
                    pass
            self._handles.clear()

    # ------------------------------------------------------------------
    # run_id resolution
    # ------------------------------------------------------------------
    def _resolve_run_id(self, run_id: Optional[str]) -> str:
        """Return ``run_id`` or the kernel per-process fallback.

        Emits a ONE-TIME WARNING (to the non-``aios`` ``episode_log``
        logger) the first time a request reaches the logger with no
        run_id, then reuses the fallback silently.
        """
        if run_id:
            return run_id
        if not self._warned_missing_run_id:
            self._warned_missing_run_id = True
            logger.warning(
                "episode event has no run_id; falling back to the "
                "kernel per-process run id %r. Requests should carry "
                "run_id end-to-end (harness --run-id).",
                _KERNEL_RUN_ID,
            )
        return _KERNEL_RUN_ID

    # ------------------------------------------------------------------
    # Core write
    # ------------------------------------------------------------------
    def _handle_for(self, run_id: str):
        """Return (creating if needed) the append file handle for run_id.
        Caller must hold ``self._lock``."""
        handle = self._handles.get(run_id)
        if handle is None:
            os.makedirs(self._dir, exist_ok=True)
            path = os.path.join(self._dir, f"{run_id}.jsonl")
            handle = open(path, "a", encoding="utf-8")
            self._handles[run_id] = handle
        return handle

    def _emit(self, event_type: str, fields: Dict[str, Any]) -> None:
        """Assemble the common envelope + ``fields`` and append one line.

        Never raises: any failure is logged at WARNING and swallowed so
        the request path is unaffected.
        """
        if not self._enabled:
            return
        try:
            run_id = self._resolve_run_id(fields.get("run_id"))
            record: Dict[str, Any] = {
                "event": event_type,
                "ts": time.time(),
                "run_id": run_id,
            }
            # Common envelope keys (besides run_id, already set).
            for key in ("trial_id", "user_id", "llm_core"):
                record[key] = fields.get(key)
            # trial_id is ALWAYS written as a string (None stays None).
            # The request envelope stringifies it ("0") while the harness
            # sends a native int on reward/store_count (0); normalizing
            # here means every reader that joins a trial's events (the
            # miss subscriber, the offline fold, the invariant checker,
            # the fast loop) sees one type. See docs/MISS_ATTRIBUTION.md.
            if record["trial_id"] is not None:
                record["trial_id"] = str(record["trial_id"])
            # Event-specific payload (everything else).
            for key, value in fields.items():
                if key in _COMMON_KEYS:
                    continue
                record[key] = value

            line = json.dumps(record, ensure_ascii=False, default=str)
            with self._lock:
                handle = self._handle_for(run_id)
                handle.write(line + "\n")
                handle.flush()
            self._notify(record)
        except Exception:  # pragma: no cover - defensive
            logger.warning(
                "episode-log write failed for event=%s (swallowed)",
                event_type,
                exc_info=True,
            )

    def _notify(self, record: Dict[str, Any]) -> None:
        # Snapshot subscribers under the lock, invoke outside it.
        with self._lock:
            subs = list(self._subscribers)
        for cb in subs:
            try:
                cb(record)
            except Exception:  # pragma: no cover - defensive
                logger.warning(
                    "episode-log subscriber raised (skipped)",
                    exc_info=True,
                )

    # ------------------------------------------------------------------
    # Event API — one method per event type
    # ------------------------------------------------------------------
    def log_write(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        memory_type: Optional[str],
        gate: Optional[str],
        threshold: Optional[float],
        max_sim: Optional[float],
        decision: str,
        memory_id: Optional[str],
        content_tokens: int,
        extraction_tokens: Optional[Dict[str, Any]] = None,
        memory_text: Optional[str] = None,
        fact_type: Optional[str] = None,
        fields_changed: Optional[List[str]] = None,
        nearest_memory_id: Optional[str] = None,
        shadow_id: Optional[str] = None,
        tier: Optional[str] = None,
    ) -> None:
        """A write decision at the novelty (add) gate.

        ``decision`` is ``"admit"`` or ``"reject"``. ``content_tokens``
        is the fixed-tokenizer count of the candidate content.
        ``extraction_tokens`` (native mode only) carries the Mem0
        extraction usage: fixed-tokenizer ``prompt_tokens`` of the full
        extraction prompt (primary) plus the provider-reported usage
        (secondary).

        ``memory_text`` is the candidate's raw content — recorded on
        EVERY write, including REJECTED ones (Subtask 11). Until the
        shadow store exists (Subtask 12), the write event is the only
        record of rejected content, which miss-attribution needs to match
        a missing fact to a ``write_gate`` loss. Defaults to ``None`` so
        callers that don't supply it (and golden captures) are unaffected.

        Write tiers (Subtask 12): ``fact_type`` / ``fields_changed`` say
        what the write changes relative to its nearest memory
        (``aios.memory.learner.fact_types``; observation only).
        ``nearest_memory_id`` is the novelty probe's nearest candidate.
        ``shadow_id`` is set on a novelty-gate reject whose text was kept
        in the shadow store. ``tier`` is ``"active"`` or ``"probation"``
        on an admit, ``None`` on a reject.
        """
        self._emit("write", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "memory_type": memory_type,
            "gate": gate, "threshold": threshold, "max_sim": max_sim,
            "decision": decision, "memory_id": memory_id,
            "content_tokens": content_tokens,
            "extraction_tokens": extraction_tokens,
            "memory_text": memory_text,
            "fact_type": fact_type,
            "fields_changed": fields_changed,
            "nearest_memory_id": nearest_memory_id,
            "shadow_id": shadow_id,
            "tier": tier,
        })

    def log_retrieval(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        query_tokens: int,
        candidates: List[Dict[str, Any]],
        kept_ids: List[str],
        threshold: Optional[float],
        redundancy_threshold: Optional[float] = None,
        thresholds_by_type: Optional[Dict[str, float]] = None,
        settings_version: Optional[int] = None,
    ) -> None:
        """Retrieval candidates + gate decision.

        Each candidate dict: ``id``, ``score`` (the value the gate
        compared against, on the gate's scale), ``raw_cosine`` where
        available, and ``text`` (the candidate's content — added in
        Subtask 11 so miss-attribution can match a missing fact to a
        retrieved-but-dropped candidate). ``kept_ids`` are the ids the
        gate kept (after BOTH retrieve gates: similarity, then
        redundancy). ``threshold`` is the similarity threshold applied
        and ``redundancy_threshold`` the redundancy threshold; both are
        None when no retrieve gate ran (Subtask 15; before, threshold
        was always None). ``thresholds_by_type`` maps a candidate
        memory type to the similarity threshold applied to it when a
        per-type threshold differs from ``threshold`` (Subtask 16);
        None otherwise. Candidates also carry ``memory_type``.
        ``settings_version`` is the learner settings version the gates
        used (learner mode only; None otherwise).
        """
        self._emit("retrieval", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "query_tokens": query_tokens,
            "candidates": candidates, "kept_ids": kept_ids,
            "threshold": threshold,
            "redundancy_threshold": redundancy_threshold,
            "thresholds_by_type": thresholds_by_type,
            "settings_version": settings_version,
        })

    def log_injection(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        injected: List[Dict[str, Any]],
        redundancy_drops: Optional[List[Dict[str, Any]]] = None,
        redundancy_pairwise: Optional[List[Dict[str, Any]]] = None,
        memory_block_text: str = "",
        memory_block_tokens: int = 0,
    ) -> None:
        """What was injected and what was dropped.

        ``injected``: list of ``{id, text}`` actually injected (``[]``
        for an empty injection). ``redundancy_drops``: list of
        ``{dropped_id, kept_id, similarity}`` (the pair that triggered
        each drop). ``redundancy_pairwise``: ``{a_id, b_id, similarity}``
        for every pair of injected memories. Both are ``None`` (not
        ``[]``) when the redundancy gate did NOT run (mode none/native),
        so "not computed" is distinguishable from "no pairs".
        ``memory_block_text`` is the injected block; ``memory_block_tokens``
        is its fixed-tokenizer count (primary).
        """
        self._emit("injection", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "injected": injected,
            "redundancy_drops": redundancy_drops,
            "redundancy_pairwise": redundancy_pairwise,
            "memory_block_text": memory_block_text,
            "memory_block_tokens": memory_block_tokens,
        })

    def log_response(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        response_text: str,
        model: Optional[str],
        provider_prompt_tokens: Optional[int],
        provider_completion_tokens: Optional[int],
    ) -> None:
        """The assistant response + provider-reported usage (secondary).

        Provider prompt/completion tokens are recorded as reported by
        the backend (``None`` when the backend reports no usage).
        """
        self._emit("response", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "response_text": response_text,
            "model": model,
            "provider_prompt_tokens": provider_prompt_tokens,
            "provider_completion_tokens": provider_completion_tokens,
        })

    def log_reward(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        reward_value: Optional[float],
        judge_scores: Optional[Dict[str, Any]] = None,
        missing_facts: Optional[List[str]] = None,
    ) -> None:
        """The trial reward + the three judge scores.

        ``missing_facts`` is empty until Subtask 10 populates it.
        """
        self._emit("reward", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "reward_value": reward_value,
            "judge_scores": judge_scores or {},
            "missing_facts": missing_facts or [],
        })

    def log_store_count(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        stored_count: int,
    ) -> None:
        """Raw stored memories for the user after the trial.

        Counted directly from the store via an UNGATED path (never
        through gated retrieval) — this is the memories-written metric.
        A gate that drops everything at retrieval still reports the real
        stored count here.
        """
        self._emit("store_count", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "stored_count": stored_count,
        })

    def log_miss(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        fact_id: Optional[str],
        fact_text: Optional[str],
        fact_category: Optional[str],
        attribution: str,
        matched_memory_id: Optional[str] = None,
        match_score: Optional[float] = None,
        match_rule: Optional[str] = None,
        fact_value: Optional[str] = None,
    ) -> None:
        """One missing fact attributed to a loss category (Subtask 11).

        Emitted by the attribution subscriber: for each fact the
        missing-fact judge flagged as relevant-but-absent, exactly one
        ``miss`` event is written, carrying the loss ``attribution`` (one
        of ``aios.memory.learner.attribution.ATTRIBUTION_CATEGORIES``) and
        the matched memory id + score as evidence (both ``None`` for
        ``never_written``). ``match_rule`` records which rule matched
        (``semantic`` / ``lexical`` / ``value``; ``None`` for
        ``never_written``) and ``fact_value`` the fact's bare value when
        the judge payload carried one. Off the request path.
        """
        self._emit("miss", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "fact_id": fact_id,
            "fact_text": fact_text, "fact_category": fact_category,
            "attribution": attribution,
            "matched_memory_id": matched_memory_id,
            "match_score": match_score,
            "match_rule": match_rule,
            "fact_value": fact_value,
        })

    def log_tier(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        memory_id: Optional[str],
        action: str,
        reason: Optional[str] = None,
        shadow_id: Optional[str] = None,
    ) -> None:
        """A probation memory changed tier (Subtask 12).

        ``action`` is ``"promote"`` (the memory was labeled used and is
        now active; ``reason="used"``) or ``"expire"`` (it was deleted
        from the store and moved to the shadow store under
        ``shadow_id``; ``reason`` is ``"max_injections"`` or
        ``"max_trials"``). Emitted by the write-tier subscriber, off the
        request path.
        """
        self._emit("tier", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "memory_id": memory_id,
            "shadow_id": shadow_id, "action": action, "reason": reason,
        })

    def log_explore(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        gate: str,
        memory_type: str,
        base_value: float,
        explore_value: float,
        settings_version: Optional[int] = None,
    ) -> None:
        """This trial runs with one learner parameter one step looser
        (Subtask 16, learner mode). Emitted once per exploring trial,
        at its first gate call; the batch loop excludes the trial from
        guardrail windows."""
        self._emit("explore", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "gate": gate, "memory_type": memory_type,
            "base_value": base_value, "explore_value": explore_value,
            "settings_version": settings_version,
        })

    def log_batch(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        batch_index: int,
        core_clock: int,
        status: str,
        settings_version: int,
        settings: Dict[str, float],
        guardrail: Optional[Dict[str, Any]],
        proposals: List[Dict[str, Any]],
        applied: Optional[str],
        pending: Optional[str],
        accepted_without_guardrail: Optional[List[str]] = None,
    ) -> None:
        """One batch of the learner's batch loop (Subtask 16): the
        guardrail result for a pending change (or None), the proposals
        with the framework's verdicts, the change applied (proposal id
        or None), and the settings after the batch. ``trial_id`` is the
        trial whose application triggered the batch.
        ``accepted_without_guardrail`` lists the free moves applied and
        accepted at once in this batch (they drop nothing the gate has
        ever scored); a single id in logs from before the follow-up."""
        self._emit("batch", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "batch_index": batch_index,
            "core_clock": core_clock, "status": status,
            "settings_version": settings_version, "settings": settings,
            "guardrail": guardrail, "proposals": proposals,
            "applied": applied, "pending": pending,
            "accepted_without_guardrail": accepted_without_guardrail,
        })

    def log_usage(
        self,
        *,
        run_id: Optional[str],
        trial_id: Optional[str],
        user_id: Optional[str],
        llm_core: Optional[str],
        labels: List[Dict[str, Any]],
        semantic_threshold: float,
        lexical_threshold: float,
        labeler_version: str,
        v2_thresholds: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Per-injected-memory usage labels for a trial (Subtask 9).

        ``labels`` is a list of ``{memory_id, semantic, lexical, used}``
        (one per injected memory; empty when there were no injections or
        an empty response). The thresholds and ``labeler_version`` are
        recorded so a label's provenance and decision rule are explicit.
        Emitted off the request path by the post-response labeler thread.
        """
        self._emit("usage", {
            "run_id": run_id, "trial_id": trial_id, "user_id": user_id,
            "llm_core": llm_core, "labels": labels,
            "semantic_threshold": semantic_threshold,
            "lexical_threshold": lexical_threshold,
            "labeler_version": labeler_version,
            **({"v2_thresholds": v2_thresholds}
               if v2_thresholds is not None else {}),
        })


# --------------------------------------------------------------------------
# Process-wide singleton accessor
# --------------------------------------------------------------------------
_SINGLETON: Optional[EpisodeLogger] = None
_SINGLETON_LOCK = threading.Lock()


def get_episode_logger(
    memory_config: Optional[Dict[str, Any]] = None,
) -> EpisodeLogger:
    """Return the process-wide :class:`EpisodeLogger`.

    Built once from ``memory_config`` (the ``memory`` config dict) on
    first call; subsequent calls return the same instance and ignore the
    argument. Call sites that don't have the config pass ``None`` after
    initialization.
    """
    global _SINGLETON
    if _SINGLETON is None:
        with _SINGLETON_LOCK:
            if _SINGLETON is None:
                _SINGLETON = EpisodeLogger.from_config(memory_config or {})
    return _SINGLETON


def reset_episode_logger_for_test(
    logger_instance: Optional[EpisodeLogger] = None,
) -> None:
    """Test hook: replace (or clear) the process-wide singleton."""
    global _SINGLETON
    with _SINGLETON_LOCK:
        if _SINGLETON is not None and logger_instance is not _SINGLETON:
            try:
                _SINGLETON.close()
            except Exception:
                pass
        _SINGLETON = logger_instance

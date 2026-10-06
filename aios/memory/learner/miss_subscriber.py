"""Online miss-attribution subscriber (Subtask 11).

The FIRST real consumer of ``EpisodeLogger.subscribe``. It buffers each
trial's events as they stream by and, when a ``reward`` event carrying
``missing_facts`` arrives, runs the pure :func:`attribute_misses` function
and emits one ``miss`` event per missing fact (via ``logger.log_miss``).

Design constraints (hard):

* **Off the request path.** The subscriber callback runs inside the
  episode logger's ``_notify`` (already off the request path — events are
  emitted by background daemons / post-response hooks). It does no I/O
  beyond the logger it was given.
* **Never raises.** Any exception in the callback is swallowed (the
  episode logger's ``_notify`` already guards subscribers, and we guard
  again here) so a miss-attribution bug can never affect the kernel.
* **Concurrent trials.** Events for different trials interleave, so the
  buffer is keyed by ``(run_id, trial_id)`` and guarded by a lock. A
  trial's prior-write context (for ``retrieval_miss`` / ``write_gate``
  across the session) is accumulated per ``(run_id, user_id)``.

A ``reward`` without ``missing_facts`` (or with an empty list) emits no
miss events — matching the invariant "a reward with N missing facts has
exactly N miss events".
"""
from __future__ import annotations

import logging
import threading
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("episode_log")

_WRITE = "write"
_REWARD = "reward"
_TRIAL_SCOPED = ("write", "retrieval", "injection", "response", "usage")


def _norm_tid(trial_id: Any) -> Any:
    """Normalize a trial_id for buffer keying.

    Trial-scoped events (write/retrieval/injection) reach the kernel
    through the request envelope, which stringifies ``trial_id`` (e.g.
    ``"0"``), while the ``reward`` event arrives from the harness with a
    native ``int`` ``trial_id`` (e.g. ``0``). Keying the per-trial buffer
    on the raw value split a single trial across two keys (``"0"`` vs
    ``0``), so the reward lookup found an EMPTY event list and
    ``attribute_misses`` ran with no retrieval candidates — every fact
    that matched a stored memory then fell through to ``retrieval_miss``
    instead of ``retrieval_gate`` (the similarity gate had actually
    surfaced-then-dropped it). Coercing to ``str`` (``None`` preserved)
    makes the two sides join. See docs/MISS_ATTRIBUTION.md.

    ``EpisodeLogger._emit`` now writes ``trial_id`` as a string at the
    source, so live events already agree; this stays as a safety net for
    events replayed from logs written before that change.
    """
    return None if trial_id is None else str(trial_id)


class MissAttributionSubscriber:
    """Buffers trial events and emits ``miss`` events on reward.

    Register with ``episode_logger.subscribe(subscriber.on_event)``.
    """

    def __init__(self, episode_logger, scorer=None):
        self._logger = episode_logger
        self._scorer = scorer  # test override; None → usage-labeler scorer
        self._lock = threading.RLock()
        # (run_id, trial_id) -> list of trial-scoped events
        self._trial_buf: Dict[Tuple[Any, Any], List[dict]] = defaultdict(list)
        # (run_id, user_id) -> accumulated write events (prior-write context)
        self._user_writes: Dict[Tuple[Any, Any], List[dict]] = defaultdict(list)

    # ------------------------------------------------------------------
    def on_event(self, event: Dict[str, Any]) -> None:
        """Episode-logger subscriber callback. Never raises."""
        try:
            self._handle(event)
        except Exception:  # pragma: no cover - defensive
            logger.warning(
                "miss-attribution subscriber failed (swallowed)",
                exc_info=True,
            )

    # ------------------------------------------------------------------
    def _handle(self, event: Dict[str, Any]) -> None:
        etype = event.get("event")
        # Ignore the events we ourselves emit, to avoid any feedback loop.
        if etype == "miss":
            return
        run_id = event.get("run_id")
        trial_id = _norm_tid(event.get("trial_id"))
        user_id = event.get("user_id")

        if etype in _TRIAL_SCOPED:
            with self._lock:
                self._trial_buf[(run_id, trial_id)].append(event)
                if etype == _WRITE:
                    self._user_writes[(run_id, user_id)].append(event)
            return

        if etype == "tier":
            # Probation expiries (Subtask 12) change what counts as
            # stored; keep them with the user's write history.
            with self._lock:
                self._user_writes[(run_id, user_id)].append(event)
            return

        if etype == _REWARD:
            self._on_reward(event)
            return
        # store_count and other events: ignored for attribution.

    # ------------------------------------------------------------------
    def _on_reward(self, reward_event: Dict[str, Any]) -> None:
        run_id = reward_event.get("run_id")
        # The reward's trial_id arrives as a native int from the harness;
        # trial-scoped events were buffered under the stringified id. Key
        # both sides through _norm_tid so they join (see _norm_tid).
        trial_id = _norm_tid(reward_event.get("trial_id"))
        user_id = reward_event.get("user_id")
        missing = reward_event.get("missing_facts") or []

        with self._lock:
            trial_events = list(self._trial_buf.get((run_id, trial_id), []))
            # Prior writes for this user, EXCLUDING this trial's own writes
            # (those are already in trial_events; attribute_misses dedups by
            # id anyway, but keep the "prior" set prior).
            this_trial_write_ids = {
                id(e) for e in trial_events if e.get("event") == _WRITE
            }
            prior_writes = [
                e for e in self._user_writes.get((run_id, user_id), [])
                if id(e) not in this_trial_write_ids
            ]
            # Clear this trial's buffer now that the reward closed it.
            self._trial_buf.pop((run_id, trial_id), None)

        if not missing:
            return  # a reward with no missing facts emits no miss events

        from aios.memory.learner.attribution import attribute_misses

        attributions = attribute_misses(
            trial_events=trial_events,
            prior_write_events=prior_writes,
            missing_facts=missing,
            scorer=self._scorer,
        )
        llm_core = reward_event.get("llm_core")
        for att in attributions:
            self._logger.log_miss(
                run_id=run_id, trial_id=trial_id, user_id=user_id,
                llm_core=llm_core,
                fact_id=att.fact_id, fact_text=att.fact_text,
                fact_category=att.fact_category,
                attribution=att.attribution,
                matched_memory_id=att.matched_memory_id,
                match_score=att.match_score,
                match_rule=att.match_rule,
                fact_value=att.fact_value,
            )


def register_miss_subscriber(episode_logger, scorer=None):
    """Build + register a :class:`MissAttributionSubscriber` on
    ``episode_logger``. Returns the subscriber (useful for tests)."""
    sub = MissAttributionSubscriber(episode_logger, scorer=scorer)
    episode_logger.subscribe(sub.on_event)
    return sub

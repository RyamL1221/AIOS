"""Write-path tiers (Subtask 12): config, shadow store, probation lifecycle.

Before this subtask the novelty (write) gate had two outcomes: admit a
write when ``max_sim < T``, otherwise drop it and keep nothing. This
module adds the MECHANISM for three tiers — later subtasks learn where
the boundaries go:

* **active**    — admitted as before (``max_sim < T``).
* **probation** — a near-miss, ``T <= max_sim < min(T + band,
  exact_duplicate_sim)``, is ADMITTED with metadata ``tier="probation"``
  instead of rejected. It is retrieved and injected exactly like an
  active memory. The first time the usage labeler marks it used it is
  promoted to active; if it is injected ``probation_max_injections``
  times without being used, or goes ``probation_max_trials`` of its
  user's trials without being kept by the similarity gate or injected,
  it is deleted from the store
  and moved to the shadow store. OFF by default (``probation_band: 0.0``).
* **shadow**    — a rejected write (or an expired probation memory) is
  kept in the learner sidecar's ``shadow_memories`` table. Shadow rows
  are never in Mem0, never retrieved, never injected.

With the default config no gate decision, stored memory, prompt or
injected content changes: the band is 0, and the shadow store only
records what was already being rejected.

Everything here runs in an :class:`EpisodeLogger` subscriber — off the
chat request path — and never raises into its caller.
"""
from __future__ import annotations

import logging
import threading
import uuid
from collections import defaultdict
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Set, Tuple

from aios.memory.learner.store import (
    SHADOW_PROBATION_EXPIRED,
    SHADOW_REJECTED,
    TIER_ACTIVE,
    TIER_EXPIRED,
    TIER_PROBATION,
)

# NOT under ``aios.*`` (same reason as the episode logger): the golden
# tests capture every ``aios.*`` record.
logger = logging.getLogger("episode_log.write_tiers")

# Tier-event actions and expiry reasons.
ACTION_PROMOTE = "promote"
ACTION_EXPIRE = "expire"
TIER_ACTIONS = (ACTION_PROMOTE, ACTION_EXPIRE)
REASON_USED = "used"
REASON_MAX_INJECTIONS = "max_injections"
REASON_MAX_TRIALS = "max_trials"

# Gate-policy modes under which a near-miss reject may be admitted on
# probation. ``linucb`` is excluded: its novelty decision for such a
# write is a REJECT (decisive=False), and admitting the write anyway
# would skip the arm's reject reward and record the reject as an admit
# under the memory id, where the trial reward is zeroed (P2-C) yet still
# counted in the equal split. See docs/WRITE_TIERS.md.
PROBATION_POLICY_MODES = frozenset({"static", "learner"})


class WriteTiersConfigError(ValueError):
    """Raised for an invalid ``memory.write_tiers`` configuration."""


def new_shadow_id() -> str:
    return uuid.uuid4().hex


@dataclass(frozen=True)
class WriteTiersConfig:
    """Validated ``memory.write_tiers`` settings."""

    fact_typing: bool = True
    shadow: bool = True
    probation_band: float = 0.0
    exact_duplicate_sim: float = 0.999
    probation_max_injections: int = 3
    probation_max_trials: int = 10
    shadow_cap_per_user: int = 500

    @classmethod
    def from_config(
        cls, memory_config: Optional[Dict[str, Any]]
    ) -> "WriteTiersConfig":
        """Build from the ``memory`` config dict, validating every key.

        A missing ``write_tiers`` block yields the defaults. Any invalid
        value raises :class:`WriteTiersConfigError` naming the key, so a
        misconfiguration fails at kernel startup rather than silently
        changing what is stored.
        """
        block = (memory_config or {}).get("write_tiers")
        if block is None:
            return cls()
        if not isinstance(block, dict):
            raise WriteTiersConfigError(
                "memory.write_tiers must be a mapping; got "
                f"{type(block).__name__}"
            )
        defaults = cls()
        known = set(cls.__dataclass_fields__)
        problems: List[str] = []

        unknown = sorted(set(block) - known)
        if unknown:
            problems.append(
                f"unknown key(s) {unknown}; valid keys: {sorted(known)}"
            )

        def _bool(key: str) -> bool:
            value = block.get(key, getattr(defaults, key))
            if not isinstance(value, bool):
                problems.append(
                    f"memory.write_tiers.{key}={value!r} must be true or "
                    "false"
                )
                return getattr(defaults, key)
            return value

        def _number(key: str) -> float:
            value = block.get(key, getattr(defaults, key))
            if isinstance(value, bool) or not isinstance(
                    value, (int, float)):
                problems.append(
                    f"memory.write_tiers.{key}={value!r} must be a number"
                )
                return float(getattr(defaults, key))
            return float(value)

        def _positive_int(key: str) -> int:
            value = block.get(key, getattr(defaults, key))
            if isinstance(value, bool) or not isinstance(value, int) or (
                    value <= 0):
                problems.append(
                    f"memory.write_tiers.{key}={value!r} must be a "
                    "positive integer"
                )
                return int(getattr(defaults, key))
            return value

        fact_typing = _bool("fact_typing")
        shadow = _bool("shadow")
        band = _number("probation_band")
        exact = _number("exact_duplicate_sim")
        max_injections = _positive_int("probation_max_injections")
        max_trials = _positive_int("probation_max_trials")
        cap = _positive_int("shadow_cap_per_user")

        if band < 0:
            problems.append(
                f"memory.write_tiers.probation_band={band!r} must be >= 0 "
                "(0.0 turns the probation tier off)"
            )
        if not (0 < exact <= 1.01):
            problems.append(
                f"memory.write_tiers.exact_duplicate_sim={exact!r} must be "
                "in (0, 1.01]"
            )
        if problems:
            raise WriteTiersConfigError(
                "Invalid write-tier configuration: " + "; ".join(problems)
                + ". Fix memory.write_tiers in config.yaml."
            )
        return cls(
            fact_typing=fact_typing, shadow=shadow, probation_band=band,
            exact_duplicate_sim=exact,
            probation_max_injections=max_injections,
            probation_max_trials=max_trials, shadow_cap_per_user=cap,
        )

    @property
    def probation_enabled(self) -> bool:
        return self.probation_band > 0

    def in_probation_band(
        self, max_sim: Optional[float], threshold: Optional[float]
    ) -> bool:
        """Whether a write the novelty gate would REJECT goes to
        probation instead: ``T <= max_sim < min(T + band,
        exact_duplicate_sim)``. Always False when the band is 0 or when
        there was no novelty probe (``max_sim`` / ``threshold`` None)."""
        if not self.probation_enabled:
            return False
        if max_sim is None or threshold is None:
            return False
        upper = min(threshold + self.probation_band,
                    self.exact_duplicate_sim)
        return threshold <= max_sim < upper


def probation_allowed(config: Optional[WriteTiersConfig],
                      gate_policy_mode: Optional[str]) -> bool:
    """Whether the probation tier is live: a band > 0 AND a gate policy
    whose reward accounting is unaffected by it."""
    return bool(
        config is not None and config.probation_enabled
        and gate_policy_mode in PROBATION_POLICY_MODES
    )


def probation_policy_warning(config: Optional[WriteTiersConfig],
                             gate_policy_mode: Optional[str]
                             ) -> Optional[str]:
    """The startup WARNING text when a probation band is configured
    under ``linucb`` (where it is ignored), else ``None``."""
    if (config is None or not config.probation_enabled
            or gate_policy_mode != "linucb"):
        return None
    return (
        "memory.write_tiers.probation_band="
        f"{config.probation_band} is IGNORED under gate_policy.mode="
        "linucb: no write is admitted on probation (a probation admit "
        "would be credited to the bandit as an admit by an arm that "
        "rejected). Probation runs under: "
        f"{sorted(PROBATION_POLICY_MODES)}."
    )


class WriteTierSubscriber:
    """Maintains the shadow store and the probation lifecycle from
    episode events.

    Register with ``episode_logger.subscribe(subscriber.on_event)``.

    * ``write``   — a reject carrying a ``shadow_id`` becomes a shadow
      row; an admit with ``tier="probation"`` starts being tracked.
    * ``retrieval`` / ``injection`` — remember which memories each
      trial saw as candidates, and which it KEPT (survived the
      similarity gate) or injected.
    * ``usage``   — a probation memory labeled used is PROMOTED; one
      injected ``probation_max_injections`` times without a "used" label
      EXPIRES.
    * ``reward``  — closes a trial for its user: a probation memory the
      trial neither kept nor injected gains an idle trial, and EXPIRES
      after ``probation_max_trials`` of them. Merely being a retrieval
      candidate does not count: with a provider that returns every
      stored memory as a candidate, it would never expire.

    State lives in the ``LearnerStore`` (``memory_stats`` rows with
    ``tier='probation'``), so it survives a kernel restart.

    ``memory_ops`` performs the two store mutations the lifecycle needs:
    ``set_memory_tier(memory_id, user_id, tier) -> bool`` and
    ``delete_memory(memory_id, user_id) -> bool``.
    """

    def __init__(self, episode_logger, store, config: WriteTiersConfig,
                 memory_ops=None):
        self._logger = episode_logger
        self._store = store
        self._config = config
        self._ops = memory_ops
        self._lock = threading.RLock()
        # (run_id, trial_id) -> memory ids that were retrieval
        # candidates in that trial / that the trial kept or injected.
        self._retrieved: Dict[Tuple[Any, Any], Set[str]] = defaultdict(set)
        self._active: Dict[Tuple[Any, Any], Set[str]] = defaultdict(set)

    # ------------------------------------------------------------------
    def on_event(self, event: Dict[str, Any]) -> None:
        """Episode-logger subscriber callback. Never raises."""
        try:
            with self._lock:
                self._handle(event)
        except Exception:  # pragma: no cover - defensive
            logger.warning(
                "write-tier subscriber failed (swallowed)", exc_info=True
            )

    def _handle(self, event: Dict[str, Any]) -> None:
        etype = event.get("event")
        if etype == "write":
            self._on_write(event)
        elif etype == "retrieval":
            key = (event.get("run_id"), event.get("trial_id"))
            for cand in event.get("candidates") or []:
                if isinstance(cand, dict) and cand.get("id"):
                    self._retrieved[key].add(cand["id"])
            self._active[key].update(
                i for i in (event.get("kept_ids") or []) if i)
        elif etype == "injection":
            key = (event.get("run_id"), event.get("trial_id"))
            for item in event.get("injected") or []:
                if isinstance(item, dict) and item.get("id"):
                    self._active[key].add(item["id"])
        elif etype == "usage":
            self._on_usage(event)
        elif etype == "reward":
            self._on_reward(event)

    # ------------------------------------------------------------------
    def _on_write(self, e: Dict[str, Any]) -> None:
        if e.get("decision") == "reject" and e.get("shadow_id"):
            if not self._config.shadow:
                return
            self._store.add_shadow(
                e["shadow_id"],
                user_id=e.get("user_id") or "",
                text=e.get("memory_text") or "",
                reason=SHADOW_REJECTED,
                run_id=e.get("run_id"), trial_id=e.get("trial_id"),
                llm_core=e.get("llm_core") or "",
                memory_type=e.get("memory_type") or "",
                fact_type=e.get("fact_type") or "",
                max_sim=e.get("max_sim"), threshold=e.get("threshold"),
                nearest_memory_id=e.get("nearest_memory_id"),
                cap_per_user=self._config.shadow_cap_per_user,
            )
            return
        if (e.get("decision") == "admit" and e.get("memory_id")
                and e.get("tier") == TIER_PROBATION):
            self._store.register_probation(
                e["memory_id"],
                user_id=e.get("user_id") or "",
                llm_core=e.get("llm_core") or "",
                fact_type=e.get("fact_type") or "",
                memory_type=e.get("memory_type") or "",
                written_trial_id=e.get("trial_id"),
                payload={
                    "text": e.get("memory_text") or "",
                    "run_id": e.get("run_id"),
                    "trial_id": e.get("trial_id"),
                    "max_sim": e.get("max_sim"),
                    "threshold": e.get("threshold"),
                    "nearest_memory_id": e.get("nearest_memory_id"),
                },
            )

    def _on_usage(self, e: Dict[str, Any]) -> None:
        for label in e.get("labels") or []:
            if not isinstance(label, dict):
                continue
            memory_id = label.get("memory_id")
            if not memory_id:
                continue
            stat = self._store.get_memory_stats(memory_id)
            if stat is None or stat.tier != TIER_PROBATION:
                continue
            used = bool(label.get("used"))
            self._store.increment_memory_stats(
                memory_id, injected=1, used=1 if used else 0)
            if used:
                self._promote(stat, e)
            elif stat.injected + 1 >= self._config.probation_max_injections:
                self._expire(stat, e, REASON_MAX_INJECTIONS)

    def _on_reward(self, e: Dict[str, Any]) -> None:
        key = (e.get("run_id"), e.get("trial_id"))
        retrieved = self._retrieved.pop(key, set())
        active = self._active.pop(key, set())
        user_id = e.get("user_id")
        if not user_id:
            return
        for stat in self._store.list_probation(user_id=user_id):
            payload = stat.probation_payload or {}
            if (payload.get("run_id") == e.get("run_id")
                    and str(payload.get("trial_id"))
                    == str(e.get("trial_id"))):
                # Written during this trial, after its retrieval ran: it
                # could not have been kept, so the trial is not idle.
                continue
            if stat.memory_id in retrieved or stat.memory_id in active:
                self._store.increment_memory_stats(
                    stat.memory_id, retrieved=1)
            if stat.memory_id in active:
                if stat.idle_trials:
                    self._store.set_idle_trials(stat.memory_id, 0)
                continue
            idle = stat.idle_trials + 1
            self._store.set_idle_trials(stat.memory_id, idle)
            if idle >= self._config.probation_max_trials:
                self._expire(stat, e, REASON_MAX_TRIALS)

    # ------------------------------------------------------------------
    def _promote(self, stat, event: Dict[str, Any]) -> None:
        if self._ops is not None:
            # Best-effort: the stored metadata is a label, the store row
            # is the lifecycle's source of truth.
            if not self._ops.set_memory_tier(
                    stat.memory_id, stat.user_id, TIER_ACTIVE):
                logger.warning(
                    "could not set tier=active on memory %s",
                    stat.memory_id)
        self._store.set_memory_tier(stat.memory_id, TIER_ACTIVE)
        self._logger.log_tier(
            run_id=event.get("run_id"), trial_id=event.get("trial_id"),
            user_id=stat.user_id or event.get("user_id"),
            llm_core=event.get("llm_core") or stat.llm_core,
            memory_id=stat.memory_id, action=ACTION_PROMOTE,
            reason=REASON_USED,
        )

    def _expire(self, stat, event: Dict[str, Any], reason: str) -> None:
        if self._ops is None or not self._ops.delete_memory(
                stat.memory_id, stat.user_id):
            # Nothing was removed, so the memory stays on probation and
            # the next event retries. Never shadow a still-stored memory.
            logger.warning(
                "could not delete expired probation memory %s; left on "
                "probation", stat.memory_id)
            return
        payload = stat.probation_payload or {}
        shadow_id = new_shadow_id()
        self._store.add_shadow(
            shadow_id,
            user_id=stat.user_id,
            text=payload.get("text") or "",
            reason=SHADOW_PROBATION_EXPIRED,
            run_id=payload.get("run_id"), trial_id=payload.get("trial_id"),
            llm_core=stat.llm_core, memory_type=stat.memory_type,
            fact_type=stat.fact_type,
            max_sim=payload.get("max_sim"),
            threshold=payload.get("threshold"),
            nearest_memory_id=payload.get("nearest_memory_id"),
            cap_per_user=self._config.shadow_cap_per_user,
        )
        self._store.set_memory_tier(stat.memory_id, TIER_EXPIRED)
        self._logger.log_tier(
            run_id=event.get("run_id"), trial_id=event.get("trial_id"),
            user_id=stat.user_id or event.get("user_id"),
            llm_core=event.get("llm_core") or stat.llm_core,
            memory_id=stat.memory_id, shadow_id=shadow_id,
            action=ACTION_EXPIRE, reason=reason,
        )


def register_write_tiers(memory_manager, episode_logger,
                         memory_config: Optional[Dict[str, Any]]):
    """Open the learner sidecar and register the write-tier subscriber.

    Called once at kernel startup. Does nothing (returns ``None``) when
    neither the shadow store nor the probation tier is enabled. Marks
    the manager as wired so its novelty rejects carry a ``shadow_id``.
    """
    config = WriteTiersConfig.from_config(memory_config)
    if not (config.shadow or config.probation_enabled):
        return None
    from aios.memory.learner.store import LearnerStore

    learner_cfg = (memory_config or {}).get("gate_learner", {}) or {}
    store = LearnerStore(
        learner_cfg.get("sidecar_path", ".aios_state/gate_learner.sqlite"),
        namespace=learner_cfg.get("namespace", "default"),
    )
    subscriber = WriteTierSubscriber(
        episode_logger, store, config, memory_ops=memory_manager)
    episode_logger.subscribe(subscriber.on_event)
    memory_manager._shadow_store_wired = bool(config.shadow)
    memory_manager._write_tier_store = store
    return subscriber

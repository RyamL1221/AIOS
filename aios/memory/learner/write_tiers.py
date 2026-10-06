"""Write-path tiers (Subtask 12): config and the shadow store.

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
  user's trials without being kept or injected, it is deleted from the
  store and moved to the shadow store. OFF by default
  (``probation_band: 0.0``). Config keys only here; the tier itself is
  not implemented yet.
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
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from aios.memory.learner.store import SHADOW_REJECTED

# NOT under ``aios.*`` (same reason as the episode logger): the golden
# tests capture every ``aios.*`` record.
logger = logging.getLogger("episode_log.write_tiers")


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


class WriteTierSubscriber:
    """Maintains the shadow store from episode events.

    Register with ``episode_logger.subscribe(subscriber.on_event)``. A
    ``write`` event for a reject carrying a ``shadow_id`` becomes a
    shadow row in the ``LearnerStore``.
    """

    def __init__(self, episode_logger, store, config: WriteTiersConfig,
                 memory_ops=None):
        self._logger = episode_logger
        self._store = store
        self._config = config
        self._ops = memory_ops
        self._lock = threading.RLock()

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

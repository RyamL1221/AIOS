"""LearnerPolicy — thresholds from the learner's batch loop (Subtask 16).

``gate_policy.mode: learner``. Each gate's threshold is the learner's
current setting for ``(gate, llm_core, memory_type)``
(:class:`aios.memory.learner.batch_loop.LearnerSettings`): novelty per
the write's memory type, similarity per candidate memory type
(``GateDecision.thresholds_by_type``), redundancy per model. Settings
start at the static tuned thresholds (``memory.static_thresholds``) and
change only through the batch loop (accepted proposals, rollbacks).

Exploration: with probability ``explore_rate`` (a hard cap on the share
of an llm_core's trials) a trial runs with ONE parameter one step
looser. The choice is made at the trial's first gate call, from a
deterministic hash of ``(seed, run_id, trial_id)``, is reused by every
gate call of that trial, and is announced by one ``explore`` episode
event (so the batch loop can exclude the trial from guardrail windows).
Trials without a ``trial_id`` never explore and are not counted.

Like the static policy it is disjoint from any reward loop.
"""
from __future__ import annotations

import logging
import threading
from collections import OrderedDict
from typing import Any, Callable, Dict, Optional

from .base import GatePolicy
from .types import (
    GATE_NOVELTY, GATE_REDUNDANCY, GATE_SIMILARITY, GateContext,
    GateDecision,
)

logger = logging.getLogger(__name__)

_MAX_TRIALS = 4096


class LearnerPolicy(GatePolicy):
    """Gate policy reading the learner's current settings."""

    mode = "learner"
    gates_enabled = True
    records_rewards = False
    log_prefix = "learner "
    reject_label = "LEARNER "
    has_wipeout_failopen = False

    def __init__(self, static_config: Dict[str, Any], batch_config,
                 bin_width: float = 0.02):
        from aios.memory.learner.batch_loop import LearnerSettings

        self.settings = LearnerSettings(static_config or {})
        self._cfg = batch_config
        self._width = bin_width
        self._emit_explore: Optional[Callable[..., None]] = None
        self._lock = threading.RLock()
        self._trials: "OrderedDict[tuple, Optional[dict]]" = OrderedDict()
        self._seen: Dict[str, int] = {}
        self._explored: Dict[str, int] = {}

    def wire(self, store, emit_explore: Optional[Callable[..., None]],
             namespace: Optional[str] = None) -> None:
        """Load stored settings and exploration counts; set the
        ``explore`` event emitter (kernel startup)."""
        self.settings.load(store, namespace=namespace)
        with self._lock:
            for t in store.bl_trials(namespace=namespace):
                core = t["llm_core"]
                self._seen[core] = self._seen.get(core, 0) + 1
                if t["explore"]:
                    self._explored[core] = self._explored.get(core, 0) + 1
        self._emit_explore = emit_explore

    # -- exploration -------------------------------------------------------
    def explore_for(self, run_id: Optional[str], trial_id: Optional[str],
                    llm_core: str, user_id: Optional[str] = None
                    ) -> Optional[dict]:
        """This trial's exploration (parameter and looser value), or
        None. Decided once per ``(run_id, trial_id)``."""
        from aios.memory.learner.batch_loop import (
            _unit_hash, looser_value, parameters,
        )

        if trial_id is None:
            return None
        key = (run_id or "", str(trial_id))
        with self._lock:
            if key in self._trials:
                return self._trials[key]
            seen = self._seen.get(llm_core, 0) + 1
            self._seen[llm_core] = seen
            explored = self._explored.get(llm_core, 0)
            rate = float(getattr(self._cfg, "explore_rate", 0.0))
            seed = getattr(self._cfg, "seed", 0)
            info = None
            if (rate > 0 and _unit_hash(seed, "explore", *key) < rate
                    and explored + 1 <= rate * seen + 1e-9):
                options = []
                for p in parameters(llm_core):
                    base = self.settings.value(*p)
                    looser = looser_value(p[0], base, self._cfg.max_step,
                                          self._width)
                    if abs(looser - base) > 1e-9:
                        options.append((p, base, looser))
                if options:
                    idx = int(_unit_hash(seed, "param", *key)
                              * len(options))
                    p, base, looser = options[min(idx, len(options) - 1)]
                    info = {"gate": p[0], "memory_type": p[2],
                            "base_value": base, "explore_value": looser,
                            "settings_version": self.settings.version(
                                llm_core)}
                    self._explored[llm_core] = explored + 1
            self._trials[key] = info
            while len(self._trials) > _MAX_TRIALS:
                self._trials.popitem(last=False)
        if info is not None and self._emit_explore is not None:
            try:
                self._emit_explore(run_id=run_id, trial_id=str(trial_id),
                                   user_id=user_id, llm_core=llm_core,
                                   **info)
            except Exception:  # pragma: no cover - defensive
                logger.warning("explore event emit failed", exc_info=True)
        return info

    def explore_share(self, llm_core: str) -> float:
        with self._lock:
            seen = self._seen.get(llm_core, 0)
            return self._explored.get(llm_core, 0) / seen if seen else 0.0

    # -- decisions -----------------------------------------------------------
    def decide(self, ctx: GateContext) -> GateDecision:
        core = ctx.llm_core
        info = self.explore_for(getattr(ctx, "run_id", None), ctx.trial_id,
                                core, ctx.user_id)

        def val(gate: str, mt: str) -> float:
            if info is not None and info["gate"] == gate and (
                    info["memory_type"] == mt):
                return info["explore_value"]
            return self.settings.value(gate, core, mt)

        by_type = None
        if ctx.gate == GATE_NOVELTY:
            mt = ctx.memory_type or ctx.task_type or ""
            threshold = val("novelty", mt)
            max_sim = ctx.max_sim if ctx.max_sim is not None else 0.0
            logger.info(
                "learner novelty gate: llm=%s task=%s threshold=%.3f "
                "max_sim=%.3f -> admit=%s", core, mt, threshold, max_sim,
                max_sim < threshold)
        elif ctx.gate == GATE_SIMILARITY:
            threshold = self.settings.value("similarity", core, "")
            types = ctx.candidate_memory_types or []
            per = {mt: val("similarity", mt) for mt in types}
            if any(abs(v - threshold) > 1e-12 for v in per.values()):
                by_type = per
        elif ctx.gate == GATE_REDUNDANCY:
            threshold = val("redundancy", "")
        else:  # pragma: no cover - closed set
            raise ValueError(f"unknown gate {ctx.gate!r}")
        decision = GateDecision(threshold=threshold,
                                thresholds_by_type=by_type)
        decision.settings_version = self.settings.version(core)
        decision.explore = info
        return decision

    def status(self) -> Dict[str, Any]:
        cores = sorted(set(self._seen) | set(
            getattr(self.settings, "_versions", {})))
        return {
            "mode": "learner",
            "gates_enabled": True,
            "settings": {c: self.settings.as_keys(c) for c in cores},
            "versions": {c: self.settings.version(c) for c in cores},
            "explore_share": {c: self.explore_share(c) for c in cores},
        }

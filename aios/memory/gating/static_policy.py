"""StaticPolicy — fixed/tuned thresholds. Subtask 6.

Wraps ``static_thresholds.resolve_threshold`` over the configured
``memory.static_thresholds`` block. The gates run (so ``gates_enabled``
is True) but the policy is entirely disjoint from any reward loop
(``records_rewards`` False): ``decide`` just resolves a fixed threshold
for the gate's ``(llm_core, task_type)`` context, and ``on_write_outcome``
/ ``update`` are the base no-ops. There is no bootstrap window, so
``bootstrap_ready`` is always True (the base default) — a tuned strict
threshold that empties a retrieval is honored exactly as before.
"""
from __future__ import annotations

import logging
from typing import Any, Dict

from .base import GatePolicy
from .types import (
    GATE_NOVELTY,
    GATE_REDUNDANCY,
    GATE_SIMILARITY,
    GateContext,
    GateDecision,
)

logger = logging.getLogger(__name__)

# Gate name → config block key. Mirrors the keys the old
# ``_static_novelty_gate_admits`` / ``_apply_static_retrieval_policy``
# read.
_GATE_TO_KEY = {
    GATE_NOVELTY: "novelty_threshold",
    GATE_SIMILARITY: "similarity_threshold",
    GATE_REDUNDANCY: "redundancy_threshold",
}


class StaticPolicy(GatePolicy):
    """Fixed-threshold gate policy (non-learning)."""

    mode = "static"
    gates_enabled = True
    records_rewards = False
    # Log prefix so the manager's shared retrieve-gate + reject lines
    # read "static ..." / "STATIC ..." exactly as the pre-refactor
    # `_apply_static_retrieval_policy` / static reject path did.
    log_prefix = "static "
    reject_label = "STATIC "
    # Static has no bootstrap wipeout fail-open, so the manager must NOT
    # emit the adaptive "honoring converged arm" line for it.
    has_wipeout_failopen = False

    def __init__(self, static_config: Dict[str, Any]):
        """``static_config`` is the ``memory.static_thresholds`` block."""
        self._config = static_config or {}

    def decide(self, ctx: GateContext) -> GateDecision:
        from aios.memory.static_thresholds import resolve_threshold

        key = _GATE_TO_KEY[ctx.gate]
        # The novelty gate decides about one write of ``memory_type``;
        # redundancy stays per model (Subtask 16).
        threshold = resolve_threshold(
            self._config[key], ctx.llm_core, ctx.task_type,
            ctx.memory_type if ctx.gate == GATE_NOVELTY else None,
        )
        # Novelty decisions log a static-worded decision line here (the
        # retrieve gates are logged by the manager's shared helper using
        # ``log_prefix``). Mirrors the pre-refactor
        # ``_static_novelty_gate_admits`` "static novelty gate:" line.
        if ctx.gate == GATE_NOVELTY:
            max_sim = ctx.max_sim if ctx.max_sim is not None else 0.0
            admit = max_sim < threshold
            logger.info(
                "static novelty gate: llm=%s task=%s threshold=%.3f "
                "max_sim=%.3f -> admit=%s",
                ctx.llm_core, ctx.task_type, threshold, max_sim, admit,
            )
        by_type = None
        if ctx.gate == GATE_SIMILARITY:
            by_type = self._similarity_by_type(ctx, threshold)
        return GateDecision(threshold=threshold, thresholds_by_type=by_type)

    def _similarity_by_type(self, ctx: GateContext, threshold: float):
        """Per-candidate-type similarity thresholds, or ``None`` when
        no candidate type resolves differently from ``threshold`` (so
        a config without ``memory_type`` entries is unchanged)."""
        from aios.memory.static_thresholds import (
            has_memory_type_overrides, resolve_threshold,
        )

        block = self._config["similarity_threshold"]
        if not ctx.candidate_memory_types or not has_memory_type_overrides(
            block, ctx.llm_core
        ):
            return None
        by_type = {
            mt: resolve_threshold(block, ctx.llm_core, ctx.task_type, mt)
            for mt in ctx.candidate_memory_types
        }
        if all(v == threshold for v in by_type.values()):
            return None
        return by_type

    def status(self) -> Dict[str, Any]:
        # Expose the raw config block so a trial can record the exact
        # thresholds that were active (mirrors the old gating_status
        # static_thresholds_config field).
        return {
            "mode": "static",
            "gates_enabled": True,
            "static_thresholds_config": self._config,
        }

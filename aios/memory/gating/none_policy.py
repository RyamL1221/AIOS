"""NonePolicy — no gating (the frozen baseline). Subtask 6.

Equivalent to the old ``adaptive off + static off`` state: no gate runs
at all. ``gates_enabled = False`` tells the call sites to skip the gate
entirely (no similarity probe, no threshold, no filtering), so add and
retrieve are byte-for-byte the pre-gate baseline.
"""
from __future__ import annotations

from typing import Any, Dict

from .base import GatePolicy
from .types import GateContext, GateDecision


class NonePolicy(GatePolicy):
    """No-op gate policy: every write is admitted, every candidate kept."""

    mode = "none"
    gates_enabled = False
    records_rewards = False

    def decide(self, ctx: GateContext) -> GateDecision:
        # Never reached on the hot path (call sites skip the gate when
        # gates_enabled is False). Defined for completeness: an
        # "admit / keep everything" decision — a threshold that admits
        # any novelty (max_sim < inf) and keeps any similarity.
        return GateDecision(threshold=None, keep_ids=None)

    def status(self) -> Dict[str, Any]:
        return {"mode": "none", "gates_enabled": False}

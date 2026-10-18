"""Pluggable gate-policy interface for AIOS memory gating (Subtask 6).

Before this package, the three memory gates (novelty on write; similarity
+ redundancy on retrieve) were implemented as scattered ``if adaptive /
elif static`` branch pairs inside ``MemoryManager`` and
``ContextInjector``, with all the LinUCB credit rules (equal-split,
P2-C, P1-A V3, reject reward + subsampling, bootstrap fail-opens, reward
normalization) inlined. This package replaces that with a single
``GatePolicy`` interface selected by one config setting
(``memory.gate_policy.mode``), so the call sites are policy-agnostic and
new policies (e.g. a future learner) drop in without touching the
manager.

Four implementations ship:

- ``NonePolicy``   — no gating (the old both-flags-off frozen baseline).
- ``StaticPolicy`` — fixed thresholds via ``static_thresholds.resolve_threshold``.
- ``LinUCBPolicy`` — wraps the existing ``PolicyManager`` / LinUCB with
  ALL of its credit rules moved inside it.
- ``LearnerPolicy`` — thresholds from the learner's batch loop
  (Subtask 16), per (gate, llm_core, memory_type), with exploration.

Design for the future (the reason ``GateDecision.keep_ids`` exists):
later subtasks add list-aware policies (relative cutoff, per-memory
priors, learned redundancy) that decide over the whole candidate list
rather than returning a single scalar threshold. ``decide`` therefore
returns a ``GateDecision`` that can carry EITHER a ``threshold`` (the
call site applies the existing comparison helper) OR an explicit
``keep_ids`` set (the call site keeps exactly those). Today's three
policies only set ``threshold``; the interface is ready for ``keep_ids``
without another refactor.
"""
from .types import GateContext, GateDecision, GateCandidate
from .base import GatePolicy
from .none_policy import NonePolicy
from .static_policy import StaticPolicy
from .learner_policy import LearnerPolicy
from .linucb_policy import LinUCBPolicy
from .factory import build_gate_policy, GatePolicyConfigError

__all__ = [
    "GateContext",
    "GateDecision",
    "GateCandidate",
    "GatePolicy",
    "NonePolicy",
    "StaticPolicy",
    "LinUCBPolicy",
    "LearnerPolicy",
    "build_gate_policy",
    "GatePolicyConfigError",
]

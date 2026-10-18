"""Data types for the gate-policy interface (Subtask 6).

``GateContext`` is the input to a policy decision; ``GateDecision`` is
the output. Both are deliberately minimal — they carry exactly what the
four current policies (none / static / linucb / learner-slot) need, plus
the ``keep_ids`` and ``candidates`` fields that make future list-aware
policies possible without another refactor.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


# Gate names (the three decision roles). Kept as plain strings (not an
# enum) so they match the existing bandit names / log ``gate`` field
# without a translation layer.
GATE_NOVELTY = "novelty"
GATE_SIMILARITY = "similarity"
GATE_REDUNDANCY = "redundancy"

# Decision-key kinds for the reward ledger (mirrors the existing closed
# set used by ``_apply_retrieval_policy``).
KIND_SYSCALL = "syscall"
KIND_INJECTOR = "injector"


@dataclass
class GateCandidate:
    """One candidate memory a list-aware policy may reason over.

    Only populated for retrieve-gate contexts that opt into candidate
    passing (future list-based policies). ``score`` is the retrieval
    similarity when known, else ``None``.
    """

    id: Optional[str]
    score: Optional[float]
    timestamp: Optional[str] = None


@dataclass
class GateContext:
    """Everything a gate policy needs to make one decision.

    Attributes:
        gate: One of ``GATE_NOVELTY`` / ``GATE_SIMILARITY`` /
            ``GATE_REDUNDANCY``.
        llm_core: Resolved model string (request param → synced →
            "unknown"). The bandit / static-override context key.
        task_type: The task/memory type used as the second context key
            ("profile" / "task" / "" ...).
        memory_type: The candidate note's raw ``memory_type`` (write
            path); often equal to ``task_type``. ``None`` on retrieve.
        user_id: The end-user scope (for the novelty similarity probe).
        trial_id: The benchmark trial id (reward-ledger join key) or
            ``None``.
        decision_key_kind: ``KIND_SYSCALL`` or ``KIND_INJECTOR`` — which
            reward-ledger namespace a recorded decision belongs to.
        candidates: Optional candidate list for list-aware policies. The
            scalar-threshold policies ignore it.
        max_sim: WRITE (novelty) only — the candidate's max similarity to
            existing memories, from the manager's single-round-trip probe.
            Lets the policy compute ``decisive`` and the reject reward
            without a second probe. ``None`` on the retrieve path.
        has_type: WRITE (novelty) only — whether a memory of this
            ``memory_type`` already exists for the user (probe signal).
            Drives the per-type bootstrap fail-open. ``None`` on retrieve.
        candidate_memory_types: SIMILARITY only (Subtask 16) — the
            distinct memory types among the candidates, so a policy with
            per-type thresholds can return one per type. ``None``
            elsewhere.
        run_id: The benchmark run id (Subtask 16; the learner policy
            keys its per-trial exploration on ``(run_id, trial_id)``).
    """

    gate: str
    llm_core: str = "unknown"
    task_type: str = ""
    memory_type: Optional[str] = None
    user_id: Optional[str] = None
    trial_id: Optional[str] = None
    decision_key_kind: str = KIND_SYSCALL
    candidates: Optional[List[GateCandidate]] = None
    max_sim: Optional[float] = None
    has_type: Optional[bool] = None
    candidate_memory_types: Optional[List[str]] = None
    run_id: Optional[str] = None


@dataclass
class GateDecision:
    """A gate policy's decision for one gate.

    A policy sets EITHER ``threshold`` (the call site applies the shared
    comparison helper for this gate) OR ``keep_ids`` (the call site keeps
    exactly those candidate ids — the plug point for future list-aware
    policies). Today's three policies always set ``threshold`` and leave
    ``keep_ids`` ``None``.

    Attributes:
        threshold: The scalar threshold for the gate, or ``None`` when
            the policy expresses its decision purely via ``keep_ids``.
        keep_ids: When not ``None``, the call site keeps exactly these
            candidate ids (list-aware policies). ``None`` for the
            scalar-threshold policies.
        handle: A policy-PRIVATE opaque payload the policy needs to
            later credit reward for this decision (e.g. the LinUCB
            ``(bandit_name, arm_index, context_vector, ...)`` tuple).
            The call site treats it as opaque and only stores it in the
            reward ledger and hands it back via ``update``.
        decision_id: An id the reward ledger keys this decision under
            (the memory_id or a synthetic ``__empty__``/``__injector__``
            key), set by the call site after it knows the outcome.
            Policies do not set this.
        decisive: Novelty: admitted by the arm's own threshold (not
            forced) with max_sim inside the grid — a different arm could
            have changed the outcome. ``None`` where inapplicable.
        forced: Novelty: the bootstrap fail-open forced admission.
            ``None`` where inapplicable.
        fail_open: The selected arm was still in its bootstrap window at
            decision time (a total wipeout would be kept). ``None`` where
            inapplicable.
        counterfactual: Retrieve (similarity): a kept-wipeout — the arm's
            own choice (empty the set) did not actually run because the
            fail-open overrode it. ``None`` where inapplicable.
        thresholds_by_type: SIMILARITY only (Subtask 16) — a threshold
            per candidate memory type; a candidate whose type is not a
            key uses ``threshold``. ``None`` (the default, and whenever
            no type would differ from ``threshold``) keeps the single
            threshold path unchanged.
        settings_version: LEARNER only — the learner settings version
            the decision used (logged on the retrieval event).
        explore: LEARNER only — this trial's exploration (parameter and
            looser value), or ``None``.
    """

    threshold: Optional[float] = None
    keep_ids: Optional[List[str]] = None
    handle: Any = None
    decision_id: Optional[str] = None
    decisive: Optional[bool] = None
    forced: Optional[bool] = None
    fail_open: Optional[bool] = None
    counterfactual: Optional[bool] = None
    thresholds_by_type: Optional[Dict[str, float]] = None
    settings_version: Optional[int] = None
    explore: Optional[Dict[str, Any]] = None

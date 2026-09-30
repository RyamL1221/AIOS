"""The ``GatePolicy`` abstract interface (Subtask 6).

Deliberately minimal — exactly the methods the four implementations
need, no more. The call sites (``MemoryManager`` / ``ContextInjector``)
depend ONLY on this interface, so a new policy drops in by implementing
it.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional

from .types import GateContext, GateDecision


class GatePolicy(ABC):
    """Selects gate thresholds/keep-sets and (optionally) learns.

    Lifecycle per gate call:
      1. ``decide(ctx)`` → ``GateDecision`` (threshold OR keep_ids +
         policy-private ``handle`` and outcome flags).
      2. The call site applies the decision (comparison helper on
         ``threshold``, or keeps ``keep_ids``), determines the outcome,
         and records ``decision`` in the reward ledger.
      3a. WRITE path only: ``on_write_outcome(decision, admitted,
          max_sim)`` lets the policy apply any inline write-time reward
          (the LinUCB reject reward). No-op for policies without one.
      3b. Later, when a trial's judge reward arrives:
          ``update(decisions, reward, trial_meta)`` credits every
          recorded decision for that trial.

    ``bootstrap_ready(decision)`` answers "is this decision's selected
    arm trustworthy yet?" — used by the retrieve-gate total-wipeout
    fail-open. ``status()`` returns a JSON-serializable snapshot for the
    ``/memory/gating_status`` endpoint.
    """

    #: Short mode name (matches ``memory.gate_policy.mode`` values).
    mode: str = "none"

    #: Whether ANY gate runs at all. False ONLY for ``NonePolicy`` (the
    #: frozen baseline), where the call sites skip the gate entirely —
    #: no similarity probe, no threshold, no filtering — so add/retrieve
    #: are byte-for-byte the pre-gate baseline. True for static/linucb.
    gates_enabled: bool = True

    #: Whether this policy records reward decisions / participates in the
    #: reward loop. False for none/static (disjoint from the bandits),
    #: True for linucb. Call sites read this to decide whether to record
    #: a decision in the pending-reward ledger.
    records_rewards: bool = False

    #: Prefix the manager prepends to its shared retrieve-gate log lines
    #: so static reads "static retrieve gate: ..." exactly as the
    #: pre-refactor ``_apply_static_retrieval_policy`` did. Empty for
    #: none/linucb ("retrieve gate: ...").
    log_prefix: str = ""

    #: Label the manager uses in the add-path reject log line so static
    #: reads "STATIC novelty gate REJECTED ..." as before. Empty for
    #: none/linucb ("novelty gate REJECTED ...").
    reject_label: str = ""

    #: Whether this policy has a total-wipeout bootstrap fail-open on the
    #: retrieve path. True only for linucb; when False the manager must
    #: not emit the adaptive "dropped all ... honoring converged arm"
    #: line (static had no such branch pre-refactor).
    has_wipeout_failopen: bool = True

    @abstractmethod
    def decide(self, ctx: GateContext) -> GateDecision:
        """Return the gate decision for ``ctx`` (threshold or keep_ids).

        Must be side-effect-free with respect to reward state (selecting
        an arm may mutate nothing that a later ``update`` depends on
        beyond what the returned ``handle`` carries).
        """
        raise NotImplementedError

    def on_write_outcome(
        self,
        decision: GateDecision,
        admitted: bool,
        max_sim: Optional[float],
    ) -> None:
        """Apply any inline write-time reward for a novelty decision.

        Called by the write path after admit/reject is known. Only the
        LinUCB policy does anything here (the confidence-scaled reject
        reward + subsampling); none/static are no-ops. Default: no-op.
        """
        return None

    def update(
        self,
        decisions: List[GateDecision],
        reward: float,
        trial_meta: Optional[Dict[str, Any]] = None,
    ) -> int:
        """Credit a trial's judge ``reward`` across recorded decisions.

        ``decisions`` is the list of ``GateDecision`` objects the ledger
        collected for this trial (their ``handle`` carries the
        policy-private payload). Returns the number of updates applied.
        Default: no-op returning 0 (none/static do not learn).
        """
        return 0

    def bootstrap_ready(self, decision: GateDecision) -> bool:
        """Whether ``decision``'s selected arm is trustworthy yet.

        Used by the retrieve-gate total-wipeout fail-open: when False,
        an arm that would empty the set is not yet trusted, so the call
        site keeps the full set. Default: True (no bootstrap window —
        none/static always "ready", so no fail-open ever fires).
        """
        return True

    @abstractmethod
    def status(self) -> Dict[str, Any]:
        """Return a JSON-serializable status snapshot for
        ``/memory/gating_status``.
        """
        raise NotImplementedError

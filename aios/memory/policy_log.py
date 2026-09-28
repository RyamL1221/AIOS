"""
Per-trial structured logging for the adaptive threshold policy.

Emits one JSON object per line (JSONL) describing each policy decision
and each reward update, so the records can be *joined to the external
benchmark's per-trial JSON logs by trial id*. The trial id is taken
verbatim from whatever the caller supplies (the benchmark's own id
field carried through ``metadata["trial_id"]`` on add/retrieve queries
and ``trial_metadata["trial_id"]`` on ``report_reward``) — this module
never invents an id scheme.

Record types (``event`` field):

- ``"select"``: a bandit chose a threshold for a gate decision.
  Fields: ``trial_id``, ``bandit``, ``value``, ``arm_index``,
  ``gate`` (the decision role: "novelty" | "similarity" |
  "redundancy"), ``llm_core``, ``task_type``, ``context`` (the feature
  vector as a list), ``ts``.
- ``"reward"``: a reward was applied to one bandit decision.
  Fields: ``trial_id``, ``bandit``, ``arm_index``, ``reward``,
  ``memory_id``, ``ts``.

The logger is inert unless an output path is configured (returned by
``PolicyTrialLogger.from_config`` only when
``memory.adaptive_policy.trial_log`` is set), so the frozen baseline
and the flag-on-but-unconfigured case write nothing.

Thread-safe: appends are serialized under a lock (memory syscalls run
on scheduler worker threads).
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


class PolicyTrialLogger:
    """Append-only JSONL logger for policy decisions and rewards."""

    def __init__(self, path: str):
        """Initialize the logger.

        Args:
            path: Filesystem path for the JSONL output. Parent
                directories are created if needed.
        """
        self.path = path
        # Run marker stamped on every emitted line. Set by MemoryManager
        # after construction to the owning PolicyManager's run_id (a
        # fresh UUID4 per kernel process), so any future analysis can
        # filter policy_trials.jsonl by run instead of by wall-clock
        # window (the append-only file is never reset). ``None`` until
        # wired; a record then carries ``run_id: null`` which is honest
        # about an un-wired logger rather than fabricating an id.
        self.run_id: Optional[str] = None
        self._lock = threading.Lock()
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        logger.info("PolicyTrialLogger writing to %s", path)

    @classmethod
    def from_config(
        cls, adaptive_config: Dict[str, Any]
    ) -> Optional["PolicyTrialLogger"]:
        """Build a logger from the ``adaptive_policy`` config block,
        or return ``None`` when no ``trial_log`` path is set.

        Args:
            adaptive_config: The ``memory.adaptive_policy`` dict.

        Returns:
            A configured logger, or ``None`` (logging disabled).
        """
        path = (adaptive_config or {}).get("trial_log")
        if not path:
            return None
        try:
            return cls(path)
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "Failed to create PolicyTrialLogger at %s: %s",
                path,
                e,
            )
            return None

    def _write(self, record: Dict[str, Any]) -> None:
        record.setdefault("ts", time.time())
        # Run marker on every line (select and reward alike). Appended
        # (not prepended) so existing keys keep their positions/values —
        # this is a purely additive field.
        record.setdefault("run_id", self.run_id)
        line = json.dumps(record, default=str)
        with self._lock:
            with open(self.path, "a") as f:
                f.write(line + "\n")

    def log_select(
        self,
        trial_id: Optional[str],
        bandit: str,
        gate: str,
        value: float,
        arm_index: int,
        llm_core: str,
        task_type: str,
        context: Any,
        fail_open: Optional[bool] = None,
        forced: Optional[bool] = None,
        decisive: Optional[bool] = None,
        wipeout_kept: Optional[bool] = None,
    ) -> None:
        """Record a threshold-selection decision.

        Args:
            trial_id: The benchmark trial id (join key), or ``None``.
            bandit: Bandit name (e.g. "novelty_threshold").
            gate: Decision role ("novelty" | "similarity" |
                "redundancy").
            value: The selected threshold value.
            arm_index: The selected arm index.
            llm_core: Bandit context — model name.
            task_type: Bandit context — task type.
            context: The context feature vector (array-like).
            fail_open: (similarity/redundancy select events) whether the
                selected arm's ``arm_updates < BOOTSTRAP_MIN_UPDATES`` at
                selection time — i.e. the arm is still in its bootstrap
                window and a total-wipeout would be kept rather than
                honored. ``None`` on gates where it does not apply (e.g.
                novelty), where the key is omitted. This is a read of
                existing state at select time, not new logic.
            forced: (novelty select events) whether the bootstrap
                fail-open forced admission (the arm's threshold would
                have rejected, but no memory of this type existed yet).
                ``None`` where inapplicable → key omitted.
            decisive: (novelty select events) whether admission was the
                arm's own threshold decision (NOT forced) with
                ``max_sim`` inside the action-space bounds, so a
                different arm could have changed the outcome. ``None``
                where inapplicable → key omitted.

            wipeout_kept: (similarity select events, Subtask 18c) an
                OUTCOME fact (not select-time): whether the fail-open
                actually fired this trial — a total wipeout was KEPT
                because the selected arm was still bootstrapping. Distinct
                from ``fail_open`` (which keeps its select-time meaning:
                "the selected arm is in its bootstrap window"). ``None``
                where inapplicable → key omitted. Because this is known
                only after filtering, the similarity select event is
                emitted after the fail-open branch.

        New fields (``fail_open``/``forced``/``decisive``/``wipeout_kept``)
        are additive and written ONLY when not ``None``, so select events
        for gates they do not apply to keep their exact prior shape.
        """
        try:
            ctx_list: List[float]
            if hasattr(context, "tolist"):
                ctx_list = context.tolist()
            else:
                ctx_list = list(context)
        except Exception:
            ctx_list = []
        record: Dict[str, Any] = {
            "event": "select",
            "trial_id": trial_id,
            "bandit": bandit,
            "gate": gate,
            "value": value,
            "arm_index": arm_index,
            "llm_core": llm_core,
            "task_type": task_type,
            "context": ctx_list,
        }
        if fail_open is not None:
            record["fail_open"] = fail_open
        if forced is not None:
            record["forced"] = forced
        if decisive is not None:
            record["decisive"] = decisive
        if wipeout_kept is not None:
            record["wipeout_kept"] = wipeout_kept
        self._write(record)

    # Maps a bandit name to its gate role, so reward events can carry a
    # ``gate`` field WITHOUT relying on the bandit↔gate 1:1
    # correspondence continuing to hold (Subtask 6 had to infer it; this
    # makes it explicit at write time). Unknown bandits map to ``None``.
    _BANDIT_TO_GATE: Dict[str, str] = {
        "novelty_threshold": "novelty",
        "similarity_threshold": "similarity",
        "redundancy_threshold": "redundancy",
    }

    def log_reward(
        self,
        trial_id: Optional[str],
        bandit: str,
        arm_index: int,
        reward: float,
        memory_id: str,
        task_type: Optional[str] = None,
        forced: Optional[bool] = None,
        decisive: Optional[bool] = None,
        counterfactual: Optional[bool] = None,
    ) -> None:
        """Record a reward applied to one bandit decision.

        Args:
            trial_id: The benchmark trial id (join key), or ``None``.
            bandit: Bandit name.
            arm_index: The arm the reward was applied to.
            reward: The scalar reward value.
            memory_id: The memory_id whose decision this reward updated
                (or a synthetic marker like ``"__novelty_reject__"`` for
                a write-time reject reward that has no written memory).
            task_type: The write/decision source (``"profile"`` /
                ``"task_context"`` / ``"conversation"`` / etc.), or
                ``None`` when not supplied. Closes the reward-record
                provenance gap identified in Subtask 1 so a future
                per-source reward scheme can distinguish sources at
                reward time without re-architecture. Optional/defaulted
                so existing callers are unaffected.
            forced: (novelty reward events) mirrors the ``forced`` fact
                of the rewarded novelty decision. ``None`` → key
                omitted.
            decisive: (novelty reward events) mirrors the ``decisive``
                fact of the rewarded novelty decision. ``None`` → key
                omitted.

        The ``gate`` field is derived from ``bandit`` via
        ``_BANDIT_TO_GATE`` and always written (mirroring the value
        already present on select events for the same bandit), so a
        future analysis need not re-infer gate from bandit.
        ``forced``/``decisive`` are additive and written ONLY when not
        ``None``, so non-novelty reward events keep their prior shape.
        ``counterfactual`` (Subtask 18c) is a similarity reward-event
        field: ``True`` when this update is the V3 kept-wipeout
        counterfactual (reward forced to 0.0 because the similarity arm's
        own choice — empty the set — did not actually run; the fail-open
        overrode it). Additive; written ONLY when not ``None``.
        """
        # ``gate`` appended after the original keys (not inserted mid-
        # record) so every pre-existing key keeps its exact position and
        # value — purely additive.
        record: Dict[str, Any] = {
            "event": "reward",
            "trial_id": trial_id,
            "bandit": bandit,
            "arm_index": arm_index,
            "reward": reward,
            "memory_id": memory_id,
            "task_type": task_type,
            "gate": self._BANDIT_TO_GATE.get(bandit),
        }
        if forced is not None:
            record["forced"] = forced
        if decisive is not None:
            record["decisive"] = decisive
        if counterfactual is not None:
            record["counterfactual"] = counterfactual
        self._write(record)

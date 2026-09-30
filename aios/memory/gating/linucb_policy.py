"""LinUCBPolicy — the adaptive bandit gate policy. Subtask 6.

Wraps the existing ``PolicyManager`` / ``LinUCBBandit`` (internals
UNCHANGED) and moves ALL of the LinUCB-specific credit rules inside this
class, exactly preserving their prior behavior:

- threshold selection + ``policy_trials`` select-event logging
  (``decide``);
- the per-type novelty bootstrap fail-open and ``forced`` / ``decisive``
  computation (``decide``, using the probe signals on the context);
- the confidence-scaled, percentile-rank reject reward with per-arm
  history + subsampling, and P2-C zeroing of the non-decisive reject
  (``on_write_outcome``);
- the per-arm total-wipeout bootstrap readiness (``bootstrap_ready``);
- equal-split reward attribution, P2-C novelty zeroing, P1-A V3
  kept-wipeout counterfactual zeroing, reward normalization (inside
  ``PolicyManager.update``), and reward-event logging (``update``).

The ``GateDecision.handle`` carries the SAME decision tuples the old
``_pending_reward_decisions`` ledger stored, so the reward math is
byte-identical:

- novelty (8-tuple): ``(bandit, arm, ctx, trial_id, max_sim, threshold,
  forced, decisive)``
- similarity/redundancy (5-tuple): ``(bandit, arm, ctx, trial_id,
  counterfactual_bool)``

The manager keeps the provider probe and the shared comparison helpers
(``_novelty_admits`` / ``_filter_by_similarity`` / ``_dedupe_by_redundancy``);
this policy owns everything bandit- and reward-related.
"""
from __future__ import annotations

import logging
import random
from collections import defaultdict, deque
from typing import Any, Dict, List, Optional

from .base import GatePolicy
from .types import (
    GATE_NOVELTY,
    GATE_REDUNDANCY,
    GATE_SIMILARITY,
    GateContext,
    GateDecision,
)

logger = logging.getLogger(__name__)

# Gate name → bandit name.
_GATE_TO_BANDIT = {
    GATE_NOVELTY: "novelty_threshold",
    GATE_SIMILARITY: "similarity_threshold",
    GATE_REDUNDANCY: "redundancy_threshold",
}


class LinUCBPolicy(GatePolicy):
    """Adaptive (LinUCB) gate policy — owns all bandit credit rules."""

    mode = "linucb"
    gates_enabled = True
    records_rewards = True

    # --- Constants (moved verbatim from MemoryManager) ---
    BOOTSTRAP_MIN_UPDATES: int = 1
    RANK_MIN_SAMPLES: int = 10
    REJECT_HISTORY_CAP: int = 200
    REJECT_REWARD_LO: float = 1.0   # normalized 0.2
    REJECT_REWARD_HI: float = 3.0   # normalized 0.6

    def __init__(self, adaptive_config: Optional[Dict[str, Any]] = None):
        adaptive_config = adaptive_config or {}
        from aios.memory.policy import PolicyManager
        from aios.memory.policy_log import PolicyTrialLogger

        alpha = float(adaptive_config.get("alpha", 1.0))
        self.policy = PolicyManager(alpha=alpha)
        self.policy_logger = PolicyTrialLogger.from_config(adaptive_config)
        if self.policy_logger is not None:
            self.policy_logger.run_id = self.policy.run_id

        # Reject-reward knobs (verbatim from the old MemoryManager).
        self._novelty_reject_reward = float(
            adaptive_config.get("reject_reward", 2.0)
        )
        self._reject_reward_sample_rate = float(
            adaptive_config.get("reject_reward_sample_rate", 0.15)
        )
        _seed = adaptive_config.get("reject_reward_sample_seed")
        self._reject_sample_rng = random.Random(_seed)
        self._reject_maxsim_history = defaultdict(
            lambda: deque(maxlen=self.REJECT_HISTORY_CAP)
        )
        # Opt-in gate trace (set by the manager after construction).
        self._gate_trace_enabled = False

        logger.info(
            "LinUCBPolicy ENABLED (alpha=%.3f, trial_log=%s, "
            "reject_reward=%.3f, run_id=%s)",
            alpha,
            getattr(self.policy_logger, "path", None),
            self._novelty_reject_reward,
            self.policy.run_id,
        )

    # -----------------------------------------------------------------
    # decide
    # -----------------------------------------------------------------
    def decide(self, ctx: GateContext) -> GateDecision:
        bandit_name = _GATE_TO_BANDIT[ctx.gate]
        threshold, arm_index, context = self.policy.select_threshold(
            bandit_name, ctx.llm_core, ctx.task_type
        )
        if ctx.gate == GATE_NOVELTY:
            return self._decide_novelty(
                ctx, bandit_name, threshold, arm_index, context
            )
        return self._decide_retrieve(
            ctx, bandit_name, threshold, arm_index, context
        )

    def _decide_novelty(
        self, ctx, bandit_name, threshold, arm_index, context
    ) -> GateDecision:
        max_sim = ctx.max_sim if ctx.max_sim is not None else 0.0
        has_type = bool(ctx.has_type)
        admit = max_sim < threshold  # mirrors _novelty_admits
        forced = False
        if not admit and not has_type:
            admit = True
            forced = True
            logger.info(
                "novelty gate BOOTSTRAP FAIL-OPEN: task_type=%s "
                "bootstrapping (0 existing memories of this type for "
                "this user); admitting first write despite "
                "threshold=%.3f max_sim=%.3f",
                ctx.task_type, threshold, max_sim,
            )
        logger.info(
            "novelty gate: llm=%s task=%s threshold=%.3f "
            "max_sim=%.3f -> admit=%s",
            ctx.llm_core, ctx.task_type, threshold, max_sim, admit,
        )
        acts = self.policy.ACTION_SPACES["novelty_threshold"]
        decisive = (
            (not forced) and admit and acts[0] <= max_sim < acts[-1]
        )
        if self.policy_logger is not None:
            self.policy_logger.log_select(
                ctx.trial_id, "novelty_threshold", "novelty",
                threshold, arm_index, ctx.llm_core, ctx.task_type,
                context, forced=forced, decisive=decisive,
            )
        if self._gate_trace_enabled:
            logger.info(
                "WRITE_TRACE novelty_gate user_id=%s memory_type=%s "
                "arm=%d threshold=%.3f max_sim=%.4f admit=%s "
                "forced=%s decisive=%s",
                ctx.user_id, ctx.task_type, arm_index, threshold,
                max_sim, admit, forced, decisive,
            )
        handle = (
            "novelty_threshold", arm_index, context, ctx.trial_id,
            max_sim, threshold, forced, decisive,
        )
        return GateDecision(
            threshold=threshold, handle=handle,
            forced=forced, decisive=decisive,
        )

    def _decide_retrieve(
        self, ctx, bandit_name, threshold, arm_index, context
    ) -> GateDecision:
        # The similarity/redundancy select-event logging and the
        # counterfactual marker are handled by the manager's orchestrator
        # (which knows the wipeout outcome). The handle carries the
        # 5-tuple with a placeholder counterfactual False; the manager
        # rewrites the counterfactual bit before recording when a
        # kept-wipeout occurred (similarity only). We return the raw
        # arm/threshold; select logging happens in log_retrieve_select.
        handle = (
            bandit_name, arm_index, context, ctx.trial_id, False,
        )
        return GateDecision(threshold=threshold, handle=handle)

    # -----------------------------------------------------------------
    # Retrieve select-event logging + fail-open readiness
    # -----------------------------------------------------------------
    def log_retrieve_select(
        self, gate, ctx, decision, fail_open=None, wipeout_kept=None
    ) -> None:
        """Emit the similarity/redundancy select event.

        Kept as an explicit hook (not folded into ``decide``) because the
        similarity select event is emitted AFTER the fail-open branch so
        it can carry the ``wipeout_kept`` outcome fact (Subtask 18c).
        """
        if self.policy_logger is None:
            return
        bandit_name, arm_index, context = (
            decision.handle[0], decision.handle[1], decision.handle[2]
        )
        gate_role = "similarity" if gate == GATE_SIMILARITY else "redundancy"
        kwargs = {}
        if fail_open is not None:
            kwargs["fail_open"] = fail_open
        if wipeout_kept is not None:
            kwargs["wipeout_kept"] = wipeout_kept
        self.policy_logger.log_select(
            ctx.trial_id, bandit_name, gate_role,
            decision.threshold, arm_index, ctx.llm_core, ctx.task_type,
            context, **kwargs,
        )

    def arm_update_count(self, decision: GateDecision) -> int:
        """Per-arm reward-update count for the decision's selected arm."""
        bandit_name, arm_index = decision.handle[0], decision.handle[1]
        return self.policy.arm_update_count(bandit_name, arm_index)

    def bootstrap_ready(self, decision: GateDecision) -> bool:
        """True once the decision's arm has >= BOOTSTRAP_MIN_UPDATES.

        When False the retrieve-gate total-wipeout fail-open keeps the
        full set (an under-informed arm cannot starve its own reward).
        """
        return self.arm_update_count(decision) >= self.BOOTSTRAP_MIN_UPDATES

    def mark_counterfactual(self, decision: GateDecision) -> None:
        """Mark a similarity decision as a kept-wipeout counterfactual.

        Rewrites the handle's 5th element to True and sets the decision
        flag. Called by the manager when the fail-open actually fired.
        """
        h = decision.handle
        decision.handle = (h[0], h[1], h[2], h[3], True)
        decision.counterfactual = True

    # -----------------------------------------------------------------
    # on_write_outcome — the inline reject reward
    # -----------------------------------------------------------------
    def on_write_outcome(self, decision, admitted, max_sim) -> None:
        if admitted:
            return
        self._reward_novelty_reject(decision)

    def _reward_novelty_reject(self, decision: GateDecision) -> None:
        handle = decision.handle
        if self.policy is None or handle is None:
            return
        bandit_name, arm_index, context_vector = handle[:3]
        trial_id = handle[3] if len(handle) > 3 else None
        max_sim = handle[4] if len(handle) > 4 else None
        dec_forced = handle[6] if len(handle) > 6 else None
        dec_decisive = handle[7] if len(handle) > 7 else None
        task_type = decision_task_type = getattr(
            decision, "_task_type", None
        )
        try:
            reward = self._confidence_scaled_reject_reward(
                arm_index, max_sim
            )
            p = self._reject_reward_sample_rate
            _rolled = (
                self._reject_sample_rng.random() if p < 1.0 else None
            )
            _sampled_out = _rolled is not None and _rolled >= p
            if _sampled_out:
                logger.debug(
                    "novelty reject subsampled OUT (p=%.3f): arm=%d "
                    "max_sim=%s (history still updated, no bandit "
                    "update)",
                    p, arm_index,
                    (f"{max_sim:.3f}" if max_sim is not None else "?"),
                )
                if self._gate_trace_enabled:
                    logger.info(
                        "WRITE_TRACE reject arm=%d max_sim=%s "
                        "task_type=%s subsample_fired=OUT reward=None "
                        "kind=none",
                        arm_index,
                        (f"{max_sim:.4f}" if max_sim is not None
                         else "None"),
                        task_type,
                    )
                return
            applied_reward = 0.0 if dec_decisive is False else reward
            self.policy.update(
                bandit_name, arm_index, context_vector, applied_reward
            )
            if self.policy_logger is not None:
                self.policy_logger.log_reward(
                    trial_id, bandit_name, arm_index, applied_reward,
                    "__novelty_reject__", task_type=task_type,
                    forced=dec_forced, decisive=dec_decisive,
                )
            logger.info(
                "novelty reject reward applied: arm=%d max_sim=%s "
                "reward=%.3f applied=%.3f task_type=%s (inline; "
                "percentile-scaled, sampled-in p=%.2f)",
                arm_index,
                (f"{max_sim:.3f}" if max_sim is not None else "?"),
                reward, applied_reward, task_type, p,
            )
            if self._gate_trace_enabled:
                kind = (
                    "fixed"
                    if abs(reward - self._novelty_reject_reward) < 1e-9
                    else "percentile"
                )
                logger.info(
                    "WRITE_TRACE reject arm=%d max_sim=%s task_type=%s "
                    "subsample_fired=IN reward=%.4f kind=%s",
                    arm_index,
                    (f"{max_sim:.4f}" if max_sim is not None else "None"),
                    task_type, applied_reward, kind,
                )
        except Exception as e:  # pragma: no cover - defensive
            logger.warning(
                "novelty reject reward failed (arm=%s): %s",
                arm_index, e,
            )

    def _confidence_scaled_reject_reward(
        self, arm_index: int, max_sim: Optional[float]
    ) -> float:
        fixed = self._novelty_reject_reward
        if max_sim is None:
            return fixed
        hist = self._reject_maxsim_history[arm_index]
        n = len(hist)
        if n < self.RANK_MIN_SAMPLES:
            hist.append(float(max_sim))
            return fixed
        rank = sum(1 for x in hist if x <= max_sim) / n
        hist.append(float(max_sim))
        lo, hi = self.REJECT_REWARD_LO, self.REJECT_REWARD_HI
        return lo + rank * (hi - lo)

    # -----------------------------------------------------------------
    # update — the deferred equal-split reward loop
    # -----------------------------------------------------------------
    def update(self, decisions, reward, trial_meta=None) -> int:
        """Apply equal-split reward across the collected decisions.

        ``decisions`` is a list of ``GateDecision`` whose ``handle``
        carries the recorded tuple and whose ``decision_id`` carries the
        ledger key (memory_id or a ``__empty__``/``__injector__`` key)
        the manager collected it under — used only for the reward-event
        log's ``memory_id`` field, so policy_trials records stay
        byte-identical. This reproduces the old ``report_reward`` Pass 2
        exactly (equal split, P2-C novelty zeroing, P1-A V3
        counterfactual zeroing, reward normalization inside
        ``PolicyManager.update``, reward-event logging). Returns the
        number of bandit updates applied.
        """
        if self.policy is None:
            return 0
        pending = []
        for d in decisions:
            h = d.handle
            bandit_name, arm_index, context_vector = h[:3]
            decision_trial_id = h[3] if len(h) > 3 else None
            dec_forced = h[6] if len(h) > 6 else None
            dec_decisive = h[7] if len(h) > 7 else None
            dec_counterfactual = self._dec_counterfactual(h, bandit_name)
            pending.append((
                d.decision_id, bandit_name, arm_index, context_vector,
                decision_trial_id, dec_forced, dec_decisive,
                dec_counterfactual,
            ))

        n_decisions = len(pending)
        split_reward = (
            float(reward) / n_decisions if n_decisions > 0 else 0.0
        )
        trial_meta = trial_meta or {}
        updates = 0
        for (
            ledger_key, bandit_name, arm_index, context_vector,
            decision_trial_id, dec_forced, dec_decisive,
            dec_counterfactual,
        ) in pending:
            try:
                applied_reward = split_reward
                if (
                    bandit_name == "novelty_threshold"
                    and dec_decisive is False
                ):
                    applied_reward = 0.0
                elif dec_counterfactual is True:
                    applied_reward = 0.0
                self.policy.update(
                    bandit_name, arm_index, context_vector,
                    applied_reward,
                )
                if self._gate_trace_enabled:
                    from aios.memory.policy import JUDGE_MAX_SCORE
                    logger.info(
                        "REWARD_TRACE bandit=%s arm=%d key=%s "
                        "split=%.4f normalized=%.4f",
                        bandit_name, arm_index, ledger_key,
                        applied_reward,
                        applied_reward / JUDGE_MAX_SCORE,
                    )
                updates += 1
                if self.policy_logger is not None:
                    self.policy_logger.log_reward(
                        decision_trial_id or trial_meta.get("trial_id"),
                        bandit_name, arm_index, applied_reward,
                        ledger_key,
                        forced=dec_forced, decisive=dec_decisive,
                        counterfactual=(
                            dec_counterfactual
                            if dec_counterfactual else None
                        ),
                    )
            except Exception as e:  # pragma: no cover
                logger.warning(
                    "LinUCBPolicy.update failed bandit=%s arm=%s (%s)",
                    bandit_name, arm_index, e,
                )
        return updates

    @staticmethod
    def _dec_counterfactual(handle, bandit_name):
        if bandit_name in (
            "similarity_threshold", "redundancy_threshold"
        ) and len(handle) > 4:
            return bool(handle[4])
        return None

    def status(self) -> Dict[str, Any]:
        bandits = {}
        for name in self.policy.bandit_names:
            bandits[name] = {
                "update_count": self.policy.update_count(name),
            }
        return {
            "mode": "linucb",
            "gates_enabled": True,
            "alpha": self.policy.alpha,
            "run_id": self.policy.run_id,
            "bandits": bandits,
        }

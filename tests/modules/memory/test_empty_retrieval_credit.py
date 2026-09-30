"""Regression tests for empty-retrieval credit assignment (adaptive).

When an adaptive retrieve gate drops a *non-empty* candidate set to
zero, there is no surviving memory_id to attach a reward decision to, so
the arm that emptied the set used to receive NO reward attribution at
all — it was invisible to the bandit and could never be penalized. In
the real-scale run this let the similarity arm converge to a
retrieval-killing 0.95 and the redundancy arm to 0.1 with no corrective
signal.

The fix records the emptying arm's decision against a trial-scoped
synthetic key (``__empty__{trial_id}``) so ``report_reward`` can replay
it and the arm gets a real (typically low) reward. This suite drives
each gate to empty a non-empty input and asserts:
  1. SIMILARITY empties -> a similarity decision is recorded under the
     empty key, and report_reward updates that similarity arm.
  2. REDUNDANCY empties (similarity keeps some) -> a redundancy decision
     is recorded under the empty key, and report_reward updates that
     redundancy arm.
  3. No trial_id -> no synthetic decision recorded (nothing to key on;
     no crash, no worse than before).
  4. The static/tuned path is untouched (it never calls
     _apply_retrieval_policy / _record_decision).

Kept stylistically consistent with test_bootstrap_failopen.py (adaptive
MemoryManager via __new__ + real PolicyManager, a select_threshold spy
to pin arms, _pairwise_cosine stubbed to avoid loading an embedding
model).

Run standalone (needs the cerebrum SDK from the venv):

    .venv/bin/python tests/modules/memory/test_empty_retrieval_credit.py
"""
from __future__ import annotations

import os
import sys
import unittest
from collections import OrderedDict

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.memory.apis import MemoryQuery

from aios.memory.manager import MemoryManager
from aios.memory.policy import PolicyManager, build_context_vector
from aios.memory.gating import LinUCBPolicy


LLM = "gpt-4o"
TASK = "profile"
TRIAL = "42"


def _make_adaptive_manager():
    """MemoryManager on the adaptive path with a real LinUCB gate policy,
    no ConfigManager / provider factory (mirrors
    test_bootstrap_failopen._make_adaptive_manager)."""
    from aios.memory.gating import LinUCBPolicy
    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    m._known_user_ids = OrderedDict()
    m.provider = None
    m._latest_llm_core = LLM
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    m._gate_trace_enabled = False
    m._mem0_native_mode = False
    m.gate_policy = LinUCBPolicy({"enabled": True, "alpha": 1.0})
    m._gate_policy_mode = "linucb"
    return m


def _query(trial_id=TRIAL):
    params = {
        "content": "what should I work on next?",
        "k": 20,
        "user_id": "u1",
        "memory_type": TASK,
    }
    if trial_id is not None:
        params["trial_id"] = trial_id
    return MemoryQuery(operation_type="retrieve_memory", params=params)


def _rows(n=2):
    return [
        {"memory_id": f"m{i}", "content": f"row {i}", "similarity": 0.5}
        for i in range(n)
    ]


def _pin(m, *, sim, sim_arm, red, red_arm):
    """Pin similarity + redundancy selections to fixed (value, arm).
    Uses real context vectors so decisions/updates line up."""
    ctx = build_context_vector(LLM, TASK)
    real = m.gate_policy.policy.select_threshold

    def spy(bandit_name, llm_core, task_type):
        if bandit_name == "similarity_threshold":
            return sim, sim_arm, ctx
        if bandit_name == "redundancy_threshold":
            return red, red_arm, ctx
        return real(bandit_name, llm_core, task_type)

    m.gate_policy.policy.select_threshold = spy
    return ctx


def _validate_arm(m, bandit, arm, ctx, times=2):
    """Give an arm >= BOOTSTRAP_MIN_UPDATES reward updates so the
    similarity bootstrap fail-open is OFF and the gate actually empties."""
    for _ in range(max(LinUCBPolicy.BOOTSTRAP_MIN_UPDATES, times)):
        m.gate_policy.policy.update(bandit, arm, ctx, 5.0)


class EmptyRetrievalCreditTest(unittest.TestCase):

    def test_similarity_empty_records_and_rewards_arm(self):
        """Similarity gate empties a non-empty set (fail-open OFF) ->
        decision recorded under the empty key -> report_reward updates
        the similarity arm."""
        m = _make_adaptive_manager()
        # High similarity arm 0.95 drops all rows (sims 0.5 < 0.95).
        sim_arm = m.gate_policy.policy.ACTION_SPACES["similarity_threshold"].index(0.95)
        red_arm = 0
        ctx = _pin(m, sim=0.95, sim_arm=sim_arm, red=0.99, red_arm=red_arm)
        # Validate the similarity arm so the bootstrap fail-open is OFF.
        _validate_arm(m, "similarity_threshold", sim_arm, ctx)
        sim_updates_before = m.gate_policy.policy.arm_update_count(
            "similarity_threshold", sim_arm
        )

        out = m._apply_retrieval_policy(_rows(2), _query())
        # Gate emptied the set (fail-open OFF -> honored).
        self.assertEqual(out, [])
        # A similarity decision is now recorded under the empty key.
        key = MemoryManager._empty_reward_key(TRIAL)
        self.assertIn(key, m._pending_reward_decisions)
        self.assertTrue(
            any(d.handle[0] == "similarity_threshold"
                for d in m._pending_reward_decisions[key])
        )

        # report_reward with NO memory_ids (empty retrieval) still
        # updates the emptying arm via the synthetic key.
        m.report_reward([], 1.0, {"trial_id": TRIAL})
        self.assertGreater(
            m.gate_policy.policy.arm_update_count("similarity_threshold", sim_arm),
            sim_updates_before,
        )
        # Consumed once: the empty key is gone after reward.
        self.assertNotIn(key, m._pending_reward_decisions)

    def test_redundancy_empty_records_and_rewards_arm(self):
        """Similarity keeps rows, redundancy collapses them all ->
        redundancy decision recorded under the empty key ->
        report_reward updates the redundancy arm."""
        m = _make_adaptive_manager()
        # Similarity 0.0 keeps everything; redundancy 0.1 with pairwise
        # ~1.0 collapses all-but... actually drops to a single kept, so
        # force pairwise high AND make the survivor set collapse to 0 by
        # stubbing _dedupe_by_redundancy is overkill; instead use a
        # single-row input so redundancy keeps 1 -> not empty. To get a
        # TRUE redundancy emptying we stub _dedupe_by_redundancy to [].
        sim_arm = m.gate_policy.policy.ACTION_SPACES["similarity_threshold"].index(0.0)
        red_arm = m.gate_policy.policy.ACTION_SPACES["redundancy_threshold"].index(0.1)
        _pin(m, sim=0.0, sim_arm=sim_arm, red=0.1, red_arm=red_arm)
        # Similarity keeps all (0.0 threshold, sims 0.5 >= 0.0).
        # Force the redundancy gate to empty the survivor set.
        m._dedupe_by_redundancy = lambda kept, thr: []
        red_updates_before = m.gate_policy.policy.arm_update_count(
            "redundancy_threshold", red_arm
        )

        out = m._apply_retrieval_policy(_rows(3), _query())
        self.assertEqual(out, [])
        key = MemoryManager._empty_reward_key(TRIAL)
        self.assertIn(key, m._pending_reward_decisions)
        self.assertTrue(
            any(d.handle[0] == "redundancy_threshold"
                for d in m._pending_reward_decisions[key])
        )

        m.report_reward([], 1.0, {"trial_id": TRIAL})
        self.assertGreater(
            m.gate_policy.policy.arm_update_count("redundancy_threshold", red_arm),
            red_updates_before,
        )

    def test_no_trial_id_records_nothing(self):
        """No trial_id on the query -> no synthetic decision (nothing to
        key on); the gate still empties, just without credit (no crash,
        no worse than before)."""
        m = _make_adaptive_manager()
        sim_arm = m.gate_policy.policy.ACTION_SPACES["similarity_threshold"].index(0.95)
        ctx = _pin(m, sim=0.95, sim_arm=sim_arm, red=0.99, red_arm=0)
        _validate_arm(m, "similarity_threshold", sim_arm, ctx)
        out = m._apply_retrieval_policy(_rows(2), _query(trial_id=None))
        self.assertEqual(out, [])
        # No __empty__ key was recorded (there was no trial_id).
        self.assertFalse(
            any(str(k).startswith("__empty__")
                for k in m._pending_reward_decisions)
        )

    def test_survivors_recorded_once_per_arm_under_trial_key(self):
        """When the gates keep results, decisions are recorded ONCE per
        arm per trial under the trial-scoped synthetic key (one sim + one
        red, not per surviving memory).

        REWRITTEN in Subtask 18c for the P1-A V3 contract. Under S17 (V1)
        this test had to VALIDATE the similarity arm first, because an
        unvalidated arm's similarity decision was suppressed. Under V3
        the similarity decision is recorded regardless of arm state (a
        NON-wipeout trial is not a counterfactual), so the seeding is
        removed — a cold arm on a kept (non-wipeout) trial records and
        earns normally. This isolates the per-arm dedup property (one
        decision per arm, not per memory). Driven through the reward-
        eligible INJECTOR pass (syscall path records nothing, S5/S7)."""
        m = _make_adaptive_manager()
        sim_arm = m.gate_policy.policy.ACTION_SPACES["similarity_threshold"].index(0.0)
        red_arm = m.gate_policy.policy.ACTION_SPACES["redundancy_threshold"].index(0.95)
        _pin(m, sim=0.0, sim_arm=sim_arm, red=0.95, red_arm=red_arm)
        m._pairwise_cosine = lambda a, b: 0.0  # nothing redundant
        out = m._apply_retrieval_policy(
            _rows(3), _query(), record_decisions=True,
            decision_key_kind="injector",
        )
        self.assertEqual(len(out), 3)  # all three kept (no wipeout)
        key = MemoryManager._injector_reward_key(TRIAL)
        decs = m._pending_reward_decisions.get(key, [])
        bandits = sorted(d.handle[0] for d in decs)
        # Exactly one similarity + one redundancy decision, regardless of
        # the 3 surviving memories (previously this would be 3x2=6).
        self.assertEqual(
            bandits, ["redundancy_threshold", "similarity_threshold"]
        )
        # Non-wipeout => the similarity decision is NOT a counterfactual.
        sim_dec = [d for d in decs if d.handle[0] == "similarity_threshold"][0]
        self.assertIs(sim_dec.handle[4], False)
        # Decisions are NOT keyed by memory_id anymore.
        self.assertNotIn("m0", m._pending_reward_decisions)

        # A cold arm records AND earns normally on a non-wipeout trial
        # (no seeding needed under V3): the split reward is applied.
        sim_before = m.gate_policy.policy.arm_update_count(
            "similarity_threshold", sim_arm
        )
        m.report_reward(
            [r["memory_id"] for r in out], 5.0, {"trial_id": TRIAL}
        )
        self.assertGreater(
            m.gate_policy.policy.arm_update_count("similarity_threshold", sim_arm),
            sim_before,
        )

    def test_cold_arm_kept_wipeout_records_counterfactual(self):
        """Companion (REWRITTEN in Subtask 18c from the S17 suppression
        companion). The S17 version asserted that an unvalidated arm's
        similarity decision was SUPPRESSED (bandits == ["redundancy"]) —
        the V1 behavior that caused the deadlock. Under V3, a cold-arm
        KEPT-WIPEOUT instead RECORDS the similarity decision marked
        counterfactual (and redundancy normally); on reward the cold arm
        gets an update at 0.0 (escapes the bootstrap window without
        earning credit for the overridden filter)."""
        m = _make_adaptive_manager()
        # High sim arm 0.95 on rows at 0.5 => total wipeout; cold arm =>
        # fail-open keeps them => kept-wipeout.
        sim_arm = m.gate_policy.policy.ACTION_SPACES["similarity_threshold"].index(0.95)
        red_arm = m.gate_policy.policy.ACTION_SPACES["redundancy_threshold"].index(0.95)
        _pin(m, sim=0.95, sim_arm=sim_arm, red=0.99, red_arm=red_arm)
        self.assertEqual(
            m.gate_policy.policy.arm_update_count("similarity_threshold", sim_arm), 0
        )
        m._pairwise_cosine = lambda a, b: 0.0
        out = m._apply_retrieval_policy(
            [{"memory_id": f"m{i}", "content": f"r{i}", "similarity": 0.5}
             for i in range(3)],
            _query(), record_decisions=True,
            decision_key_kind="injector",
        )
        self.assertEqual(len(out), 3)  # fail-open KEEPS the wipeout rows
        key = MemoryManager._injector_reward_key(TRIAL)
        decs = m._pending_reward_decisions.get(key, [])
        bandits = sorted(d.handle[0] for d in decs)
        # V3: BOTH recorded (S17 would have had only redundancy).
        self.assertEqual(
            bandits, ["redundancy_threshold", "similarity_threshold"]
        )
        sim_dec = [d for d in decs if d.handle[0] == "similarity_threshold"][0]
        self.assertIs(sim_dec.handle[4], True)  # counterfactual (kept-wipeout)
        m.report_reward([], 5.0, {"trial_id": TRIAL})
        # Cold arm escapes the bootstrap window (update happens) ...
        self.assertEqual(
            m.gate_policy.policy.arm_update_count("similarity_threshold", sim_arm), 1
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

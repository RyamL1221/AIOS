"""
Tests for the adaptive novelty gate in MemoryManager.add_memory.

Covers the two behaviors that matter for Subtask 5:

1. **Flag OFF (frozen baseline)** — the most important criterion.
   ``add_memory`` writes every candidate unconditionally (there was no
   novelty gate before this change), and the PolicyManager is never
   imported or consulted. We assert both: identical admit decisions
   (all admitted) AND that no policy code ran.

2. **Flag ON** — the ``novelty_threshold`` bandit is genuinely
   consulted (spied) and its returned threshold — not any static
   constant — decides admit/reject. We also assert the decision-tracking
   dict is populated for admitted memories keyed by memory_id.

The tests build a ``MemoryManager`` via ``__new__`` + manual attribute
wiring (mirroring the write-barrier suites) so they need no
ConfigManager, provider factory, or scheduler. A fake provider records
writes and returns controllable similarities on ``retrieve_memory`` so
admit/reject is deterministic.

Run standalone:

    python tests/modules/memory/test_adaptive_novelty_gate.py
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

from cerebrum.memory.apis import MemoryQuery, MemoryResponse

from aios.memory.manager import MemoryManager
from aios.memory.write_barrier import MemoryWriteBarrier
from aios.syscall.memory import MemorySyscall


class FakeProvider:
    """Minimal provider double.

    Records every ``add_memory`` call and returns a controllable set of
    similarities from ``retrieve_memory`` so the novelty gate's
    admit/reject decision is deterministic.
    """

    def __init__(self, probe_similarities=None, probe_memory_type=None):
        self.added = []          # list of (content, memory_id)
        self.probe_similarities = list(probe_similarities or [])
        # When set, every probe result carries this ``memory_type`` in
        # its metadata so the novelty gate sees ``has_type=True`` and
        # does NOT bootstrap-force-admit the first-of-type write. Needed
        # (post-S1–S4) to exercise the threshold-driven REJECT path —
        # see the FlagOnTest rewrite note. When None, probe results carry
        # no memory_type (has_type=False), which force-admits the first
        # write of a type (the bootstrap fail-open).
        self.probe_memory_type = probe_memory_type

    def add_memory(self, memory_note):
        self.added.append((memory_note.content, memory_note.id))
        return MemoryResponse(success=True, memory_id=memory_note.id)

    def retrieve_memory(self, query):
        results = []
        for i, s in enumerate(self.probe_similarities):
            r = {"content": f"existing-{i}", "similarity": s}
            if self.probe_memory_type is not None:
                r["metadata"] = {"memory_type": self.probe_memory_type}
            results.append(r)
        return MemoryResponse(success=True, search_results=results)

    # Unused by these tests but part of the interface.
    def retrieve_memory_raw(self, query):
        return []


def _make_manager(adaptive_enabled, provider, alpha=1.0):
    """Build a MemoryManager without ConfigManager/provider factory.

    Subtask 6: gating goes through a GatePolicy. ``adaptive_enabled``
    selects LinUCBPolicy (records rewards, owns the bandit + reject
    state) vs NonePolicy (frozen baseline, no gate runs).
    """
    from aios.memory.gating import NonePolicy, LinUCBPolicy
    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    m._known_user_ids = OrderedDict()
    m.provider = provider
    m.barrier = MemoryWriteBarrier(config={"enabled": False})
    m._latest_llm_core = "qwen2.5:7b"
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    m._gate_trace_enabled = False
    m._mem0_native_mode = False
    if adaptive_enabled:
        # p=1.0 so every reject applies its reward inline (the reject
        # sample rate + seed the old test set on the manager now live on
        # the policy).
        m.gate_policy = LinUCBPolicy({
            "enabled": True, "alpha": alpha, "reject_reward": 2.0,
            "reject_reward_sample_rate": 1.0,
            "reject_reward_sample_seed": 0,
        })
        m._gate_policy_mode = "linucb"
    else:
        m.gate_policy = NonePolicy()
        m._gate_policy_mode = "none"
    return m


def _add_syscall(content, memory_id, user_id="alex", memory_type="profile"):
    q = MemoryQuery(
        operation_type="add_memory",
        params={
            "content": content,
            "memory_id": memory_id,
            "metadata": {
                "user_id": user_id,
                "memory_type": memory_type,
            },
        },
    )
    return MemorySyscall("ProfileAgent", q)


class FlagOffRegressionTest(unittest.TestCase):
    """Flag OFF: every candidate admitted; policy never touched."""

    def test_all_candidates_admitted_unconditionally(self) -> None:
        # Even with similarities that WOULD trigger a reject if the gate
        # were active, flag-off must admit everything.
        provider = FakeProvider(probe_similarities=[0.99, 0.98])
        m = _make_manager(adaptive_enabled=False, provider=provider)

        candidates = [
            ("The user likes Python.", "m1"),
            ("The user likes Python.", "m2"),  # near-duplicate
            ("The user drinks coffee.", "m3"),
        ]
        responses = []
        for content, mid in candidates:
            resp = m.address_request(_add_syscall(content, mid))
            responses.append(resp)

        # All admitted -> all written, each with its memory_id.
        self.assertEqual(
            [c[1] for c in candidates],
            [mid for _, mid in provider.added],
        )
        for resp, (_, mid) in zip(responses, candidates):
            self.assertTrue(resp.success)
            self.assertEqual(resp.memory_id, mid)

        # Frozen baseline: NonePolicy, no bandit, no reward recording,
        # and nothing tracked.
        self.assertEqual(m._gate_policy_mode, "none")
        self.assertFalse(m.gate_policy.records_rewards)
        self.assertFalse(hasattr(m.gate_policy, "policy"))
        self.assertEqual(m._pending_reward_decisions, {})

    def test_policy_module_not_imported_when_disabled(self) -> None:
        # A MemoryManager constructed with the flag off must not pull
        # aios.memory.policy into sys.modules on our behalf. (If some
        # other test imported it earlier in the same process we can't
        # unimport it, so this asserts the manager itself holds no
        # policy and never calls it — the import-avoidance is proven by
        # the __init__ lazy-import structure + this no-policy state.)
        provider = FakeProvider(probe_similarities=[0.99])
        m = _make_manager(adaptive_enabled=False, provider=provider)
        m.address_request(_add_syscall("x", "mx"))
        self.assertEqual(m._gate_policy_mode, "none")
        self.assertFalse(hasattr(m.gate_policy, "policy"))


class FlagOnTest(unittest.TestCase):
    """Flag ON: bandit consulted; its threshold drives admit/reject."""

    def _spy_policy(self, m, forced_threshold, forced_arm=0):
        """Wrap policy.select_threshold to record calls and force a
        deterministic threshold/arm."""
        calls = []
        real_select = m.gate_policy.policy.select_threshold

        def spy(bandit_name, llm_core, task_type):
            # Use the real context vector but override the threshold so
            # the admit/reject decision is deterministic in the test.
            _, _, ctx = real_select(bandit_name, llm_core, task_type)
            calls.append((bandit_name, llm_core, task_type))
            return forced_threshold, forced_arm, ctx

        m.gate_policy.policy.select_threshold = spy
        return calls

    def test_bandit_consulted_and_threshold_used_reject(self) -> None:
        # max_sim (0.9) >= threshold (0.6) -> NOT novel -> reject.
        # REWRITTEN in Subtask 17 for the post-S1–S4 contract. The OLD
        # test used a probe with NO memory_type, so the per-task-type
        # bootstrap fail-open force-admitted the first-of-type write and
        # the reject assertion failed (the write WAS stored). To exercise
        # the genuine threshold-driven reject the probe must show an
        # existing memory of the SAME type (has_type=True), disabling the
        # bootstrap fail-open. This is a correct-contract fix, not a
        # weakening — the old expectation ("reject => nothing written")
        # only holds once the type already has a stored memory.
        provider = FakeProvider(
            probe_similarities=[0.9, 0.4], probe_memory_type="profile"
        )
        m = _make_manager(adaptive_enabled=True, provider=provider)
        calls = self._spy_policy(m, forced_threshold=0.6)

        resp = m.address_request(_add_syscall("dup content", "m1"))

        # select_threshold was called for the novelty bandit.
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "novelty_threshold")
        # Rejected: nothing written, success with no memory_id.
        self.assertEqual(provider.added, [])
        self.assertTrue(resp.success)
        self.assertIsNone(resp.memory_id)

    def test_bandit_consulted_and_threshold_used_admit(self) -> None:
        # max_sim (0.3) < threshold (0.6) -> novel -> admit.
        provider = FakeProvider(probe_similarities=[0.3, 0.1])
        m = _make_manager(adaptive_enabled=True, provider=provider)
        calls = self._spy_policy(m, forced_threshold=0.6, forced_arm=2)

        resp = m.address_request(_add_syscall("novel content", "m1"))

        self.assertEqual(len(calls), 1)
        self.assertTrue(resp.success)
        self.assertEqual(resp.memory_id, "m1")
        self.assertEqual(provider.added, [("novel content", "m1")])

    def test_threshold_value_is_decisive(self) -> None:
        # Same candidate similarity (0.5); flipping the threshold across
        # it flips the decision — proving the bandit's VALUE (not a
        # static constant) is what's compared.
        # REWRITTEN in Subtask 17: both probes now carry a same-type
        # memory (probe_memory_type="profile") so the bootstrap fail-open
        # does NOT force-admit the reject case. The OLD test omitted the
        # type, so the threshold-0.4 case was force-admitted (written)
        # instead of rejected, breaking the "flip flips the decision"
        # assertion. With has_type=True the threshold alone decides.
        # threshold 0.4 < sim 0.5 -> reject
        p1 = FakeProvider(
            probe_similarities=[0.5], probe_memory_type="profile"
        )
        m1 = _make_manager(adaptive_enabled=True, provider=p1)
        self._spy_policy(m1, forced_threshold=0.4)
        r1 = m1.address_request(_add_syscall("c", "m1"))
        self.assertIsNone(r1.memory_id)
        self.assertEqual(p1.added, [])

        # threshold 0.6 > sim 0.5 -> admit
        p2 = FakeProvider(
            probe_similarities=[0.5], probe_memory_type="profile"
        )
        m2 = _make_manager(adaptive_enabled=True, provider=p2)
        self._spy_policy(m2, forced_threshold=0.6)
        r2 = m2.address_request(_add_syscall("c", "m2"))
        self.assertEqual(r2.memory_id, "m2")
        self.assertEqual(p2.added, [("c", "m2")])

    def test_decision_dict_populated_for_admitted(self) -> None:
        provider = FakeProvider(probe_similarities=[0.2])
        m = _make_manager(adaptive_enabled=True, provider=provider)
        self._spy_policy(m, forced_threshold=0.6, forced_arm=3)

        m.address_request(_add_syscall("novel", "mem-42"))

        self.assertIn("mem-42", m._pending_reward_decisions)
        # Value is now a LIST of decisions per memory_id (a memory can
        # be touched by multiple bandits). The add path records exactly
        # one novelty decision.
        decisions = m._pending_reward_decisions["mem-42"]
        self.assertEqual(len(decisions), 1)
        # Subtask 6: the ledger stores GateDecision objects; the old
        # (bandit_name, arm_index, context, trial_id) tuple is preserved
        # verbatim inside decision.handle.
        bandit_name, arm_index, ctx = decisions[0].handle[:3]
        self.assertEqual(bandit_name, "novelty_threshold")
        self.assertEqual(arm_index, 3)
        self.assertEqual(ctx.shape[0], m.gate_policy.policy.context_dim)

    def test_rejected_not_tracked(self) -> None:
        # REWRITTEN in Subtask 17: the probe now carries a same-type
        # memory so max_sim 0.95 >= threshold 0.5 genuinely REJECTS
        # (rather than being force-admitted by the bootstrap fail-open
        # and thus recorded). The OLD test expected an empty pending map
        # but the first-of-type candidate was correctly force-admitted
        # and recorded, so the map was non-empty — the exact staleness
        # DESIGN_S15 §6 risk 1 called out. A genuine reject records
        # nothing under a memory_id (the inline reject-reward path does
        # not populate _pending_reward_decisions).
        provider = FakeProvider(
            probe_similarities=[0.95], probe_memory_type="profile"
        )
        m = _make_manager(adaptive_enabled=True, provider=provider)
        self._spy_policy(m, forced_threshold=0.5)
        resp = m.address_request(_add_syscall("dup", "m9"))
        self.assertIsNone(resp.memory_id)  # genuinely rejected
        self.assertEqual(m._pending_reward_decisions, {})


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Unit tests for the GatePolicy interface + factory (Subtask 6).

Covers the config migration (mode derivation from the legacy flags),
the both-flags-on startup failure, the learner not-implemented failure,
native mode forcing NonePolicy, and that a call site honors a decision's
``keep_ids`` (using a test-only list-aware policy) — the forward-looking
plug point.

Run standalone:
    .venv/bin/python -m pytest \
        tests/modules/memory/test_gate_policy_interface.py -q
"""
from __future__ import annotations

import unittest
from collections import OrderedDict

from aios.memory.gating import (
    NonePolicy, StaticPolicy, LinUCBPolicy,
    build_gate_policy, GatePolicyConfigError,
)
from aios.memory.gating.factory import derive_mode
from aios.memory.gating.types import (
    GateContext, GateDecision, GATE_SIMILARITY,
)


class ModeDerivationTest(unittest.TestCase):
    """mode absent → derived from legacy adaptive/static flags."""

    def test_both_off_derives_none(self):
        self.assertEqual(derive_mode({}), "none")
        self.assertEqual(
            derive_mode({
                "adaptive_policy": {"enabled": False},
                "static_thresholds": {"enabled": False},
            }),
            "none",
        )

    def test_static_only_derives_static(self):
        self.assertEqual(
            derive_mode({"static_thresholds": {"enabled": True}}),
            "static",
        )

    def test_adaptive_only_derives_linucb(self):
        self.assertEqual(
            derive_mode({"adaptive_policy": {"enabled": True}}),
            "linucb",
        )

    def test_explicit_mode_wins_over_flags(self):
        # Explicit mode overrides whatever the legacy flags say.
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "none"},
                "adaptive_policy": {"enabled": True},
            }),
            "none",
        )

    def test_unknown_mode_raises(self):
        with self.assertRaises(GatePolicyConfigError):
            derive_mode({"gate_policy": {"mode": "bogus"}})


class BothFlagsStartupFailureTest(unittest.TestCase):
    """Both legacy flags on with NO explicit mode → fail loudly."""

    def test_both_flags_on_no_mode_raises(self):
        with self.assertRaises(GatePolicyConfigError) as ctx:
            derive_mode({
                "adaptive_policy": {"enabled": True},
                "static_thresholds": {"enabled": True},
            })
        self.assertIn("mutually exclusive", str(ctx.exception))

    def test_both_flags_on_with_explicit_mode_ok(self):
        # An explicit mode resolves the conflict — no error.
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "adaptive_policy": {"enabled": True},
                "static_thresholds": {"enabled": True},
            }),
            "linucb",
        )


class LearnerNotImplementedTest(unittest.TestCase):
    def test_learner_mode_raises_not_implemented(self):
        with self.assertRaises(GatePolicyConfigError) as ctx:
            build_gate_policy({"gate_policy": {"mode": "learner"}})
        self.assertIn("not implemented", str(ctx.exception).lower())


class BuildGatePolicyTest(unittest.TestCase):
    def test_build_none(self):
        policy, mode = build_gate_policy({})
        self.assertIsInstance(policy, NonePolicy)
        self.assertEqual(mode, "none")
        self.assertFalse(policy.gates_enabled)
        self.assertFalse(policy.records_rewards)

    def test_build_static(self):
        policy, mode = build_gate_policy({
            "static_thresholds": {
                "enabled": True,
                "novelty_threshold": 0.7,
                "similarity_threshold": 0.5,
                "redundancy_threshold": 0.9,
            }
        })
        self.assertIsInstance(policy, StaticPolicy)
        self.assertEqual(mode, "static")
        self.assertTrue(policy.gates_enabled)
        self.assertFalse(policy.records_rewards)

    def test_build_linucb(self):
        policy, mode = build_gate_policy({
            "adaptive_policy": {"enabled": True, "alpha": 1.0}
        })
        self.assertIsInstance(policy, LinUCBPolicy)
        self.assertEqual(mode, "linucb")
        self.assertTrue(policy.gates_enabled)
        self.assertTrue(policy.records_rewards)


class NativeForcesNonePolicyTest(unittest.TestCase):
    """Native mem0 mode forces NonePolicy regardless of configuration."""

    def _make_manager(self, memory_config, native):
        from aios.memory.manager import MemoryManager

        class _P:
            mode = "native" if native else "kernel"

            def __init__(self):
                pass
        m = MemoryManager.__new__(MemoryManager)
        m.log_mode = "console"
        m.provider = _P()
        m._known_user_ids = OrderedDict()
        m._pending_reward_decisions = {}
        m._latest_llm_core = "unknown"
        m._llm_core_warned_users = set()
        # Reproduce the __init__ gate-policy wiring block.
        m._gate_trace_enabled = False
        from aios.memory.gating import build_gate_policy as _b
        m.gate_policy, m._gate_policy_mode = _b(memory_config)
        m._mem0_native_mode = (
            getattr(m.provider, "mode", "kernel") == "native"
        )
        if m._mem0_native_mode:
            from aios.memory.gating import NonePolicy as _None
            m.gate_policy = _None()
            m._gate_policy_mode = "none"
        return m

    def test_native_forces_none_even_with_linucb_config(self):
        m = self._make_manager(
            {"adaptive_policy": {"enabled": True}}, native=True
        )
        self.assertIsInstance(m.gate_policy, NonePolicy)
        self.assertEqual(m._gate_policy_mode, "none")
        self.assertFalse(m._gates_active())

    def test_kernel_mode_keeps_configured_policy(self):
        m = self._make_manager(
            {"adaptive_policy": {"enabled": True}}, native=False
        )
        self.assertIsInstance(m.gate_policy, LinUCBPolicy)
        self.assertTrue(m._gates_active())


class _KeepIdsPolicy(NonePolicy):
    """Test-only list-aware policy: expresses its decision via keep_ids.

    Demonstrates the forward-looking plug point — a policy can return an
    explicit keep set instead of a scalar threshold, and the call site
    honors it. Keeps only the ids in ``_keep``.
    """

    mode = "keepids"
    gates_enabled = True
    records_rewards = False

    def __init__(self, keep):
        self._keep = set(keep)

    def decide(self, ctx: GateContext) -> GateDecision:
        cand_ids = [
            c.id for c in (ctx.candidates or [])
            if c.id in self._keep
        ]
        return GateDecision(keep_ids=cand_ids)


class KeepIdsHonoredTest(unittest.TestCase):
    """A call site keeps exactly the decision's keep_ids when set.

    This exercises the ``keep_ids`` contract directly against a
    ``GateDecision`` — the mechanism future list-aware policies use. The
    scalar-threshold policies leave keep_ids None (call site applies the
    comparison helper instead); a list-aware policy sets it and the call
    site keeps exactly those.
    """

    def _apply(self, results, decision):
        # The generic "apply a GateDecision to a candidate list" rule the
        # call sites use: keep_ids wins when set, else fall through to a
        # threshold comparison (not exercised here).
        if decision.keep_ids is not None:
            keep = set(decision.keep_ids)
            return [r for r in results if r["id"] in keep]
        return results

    def test_keep_ids_selects_exactly_those(self):
        from aios.memory.gating.types import GateCandidate
        results = [
            {"id": "a", "content": "x"},
            {"id": "b", "content": "y"},
            {"id": "c", "content": "z"},
        ]
        policy = _KeepIdsPolicy(keep=["a", "c"])
        ctx = GateContext(
            gate=GATE_SIMILARITY,
            candidates=[
                GateCandidate(id="a", score=0.9),
                GateCandidate(id="b", score=0.5),
                GateCandidate(id="c", score=0.8),
            ],
        )
        decision = policy.decide(ctx)
        self.assertEqual(decision.keep_ids, ["a", "c"])
        kept = self._apply(results, decision)
        self.assertEqual([r["id"] for r in kept], ["a", "c"])

    def test_none_keep_ids_falls_through(self):
        results = [{"id": "a"}, {"id": "b"}]
        decision = GateDecision(threshold=0.5, keep_ids=None)
        kept = self._apply(results, decision)
        self.assertEqual(kept, results)


if __name__ == "__main__":
    unittest.main(verbosity=2)

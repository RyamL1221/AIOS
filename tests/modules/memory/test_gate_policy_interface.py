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

    def test_explicit_mode_wins_over_matching_flag(self):
        # Explicit mode is authoritative when a legacy flag MATCHES it
        # (Subtask 7 tightened this: a DISAGREEING flag now conflicts —
        # see ModeLegacyFlagConflictTest).
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "adaptive_policy": {"enabled": True},
            }),
            "linucb",
        )
        # And when the disagreeing flag is OFF, the mode still wins.
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "none"},
                "adaptive_policy": {"enabled": False},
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

    def test_both_flags_on_with_explicit_mode_now_conflicts(self):
        # Subtask 7: an explicit mode no longer silently absorbs BOTH
        # legacy flags — the one that disagrees with the mode conflicts.
        # mode=linucb agrees with adaptive but DISAGREES with static, so
        # this now fails (previously it resolved to linucb).
        with self.assertRaises(GatePolicyConfigError):
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "adaptive_policy": {"enabled": True},
                "static_thresholds": {"enabled": True},
            })

    def test_explicit_mode_with_only_matching_flag_ok(self):
        # mode=linucb + only the matching adaptive flag on = valid.
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "adaptive_policy": {"enabled": True},
                "static_thresholds": {"enabled": False},
            }),
            "linucb",
        )


class ModeLegacyFlagConflictTest(unittest.TestCase):
    """Explicit mode + a DISAGREEING legacy flag → startup failure
    (Subtask 7 carry-over)."""

    def test_static_mode_with_adaptive_flag_conflicts(self):
        with self.assertRaises(GatePolicyConfigError) as ctx:
            derive_mode({
                "gate_policy": {"mode": "static"},
                "adaptive_policy": {"enabled": True},
            })
        self.assertIn("Conflicting gate configuration", str(ctx.exception))

    def test_linucb_mode_with_static_flag_conflicts(self):
        with self.assertRaises(GatePolicyConfigError) as ctx:
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "static_thresholds": {"enabled": True},
            })
        self.assertIn("Conflicting gate configuration", str(ctx.exception))

    def test_none_mode_with_adaptive_flag_conflicts(self):
        with self.assertRaises(GatePolicyConfigError):
            derive_mode({
                "gate_policy": {"mode": "none"},
                "adaptive_policy": {"enabled": True},
            })

    def test_none_mode_with_static_flag_conflicts(self):
        with self.assertRaises(GatePolicyConfigError):
            derive_mode({
                "gate_policy": {"mode": "none"},
                "static_thresholds": {"enabled": True},
            })

    # --- Valid combinations: matching / off / unset flags ---

    def test_linucb_mode_with_matching_adaptive_flag_ok(self):
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "adaptive_policy": {"enabled": True},
            }),
            "linucb",
        )

    def test_static_mode_with_matching_static_flag_ok(self):
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "static"},
                "static_thresholds": {"enabled": True},
            }),
            "static",
        )

    def test_static_mode_with_adaptive_flag_off_ok(self):
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "static"},
                "adaptive_policy": {"enabled": False},
            }),
            "static",
        )

    def test_linucb_mode_with_static_flag_off_ok(self):
        self.assertEqual(
            derive_mode({
                "gate_policy": {"mode": "linucb"},
                "static_thresholds": {"enabled": False},
            }),
            "linucb",
        )

    def test_none_mode_with_no_flags_ok(self):
        self.assertEqual(
            derive_mode({"gate_policy": {"mode": "none"}}), "none"
        )

    def test_current_config_yaml_is_consistent(self):
        # The shipped config.yaml must not trip the conflict check.
        import os
        import yaml
        here = os.path.dirname(os.path.abspath(__file__))
        root = os.path.abspath(os.path.join(here, "..", "..", ".."))
        cfg_path = os.path.join(root, "aios", "config", "config.yaml")
        if not os.path.exists(cfg_path):
            self.skipTest("config.yaml not present")
        mem = yaml.safe_load(open(cfg_path))["memory"]
        # Should not raise, and (currently) resolves to linucb.
        mode = derive_mode(mem)
        self.assertIn(mode, ("none", "static", "linucb"))


class LearnerModeNeedsLoopsTest(unittest.TestCase):
    # Subtask 16 implemented learner mode (it used to fail as "not
    # implemented"); without the fast loop and the batch loop it still
    # fails at startup, naming both switches.
    def test_learner_mode_without_loops_fails(self):
        with self.assertRaises(GatePolicyConfigError) as ctx:
            build_gate_policy({"gate_policy": {"mode": "learner"}})
        msg = str(ctx.exception)
        self.assertIn("fast_loop.enabled", msg)
        self.assertIn("batch_loop.enabled", msg)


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

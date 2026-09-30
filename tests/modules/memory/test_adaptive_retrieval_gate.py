"""
Tests for the adaptive retrieval gates + report_reward loop.

Subtask 6 wires ``retrieve_memory`` (the ``address_request``
retrieve branch) to two bandits behind the same
``memory.adaptive_policy.enabled`` flag, and completes the
``report_reward`` → ``PolicyManager.update`` loop.

Coverage:

(a) Flag OFF — retrieve returns the provider's results unchanged
    (same set/order/count); PolicyManager is never consulted.
(b) Flag ON — the ``similarity_threshold`` bandit is consulted and its
    value excludes a low-similarity candidate.
(c) Flag ON — the ``redundancy_threshold`` bandit drops a near-duplicate
    result (keeping the higher-ranked one).
(d) report_reward end-to-end — a flag-on retrieval records decisions;
    report_reward updates the correct bandits/arms for the involved
    memory_ids and cleans up the pending-decision entries.

Managers are built via ``__new__`` + manual wiring (no ConfigManager /
provider factory / scheduler). ``_pairwise_cosine`` is monkeypatched to
a deterministic content-based stub so the redundancy test needs no
embedding model.

Run standalone:

    python tests/modules/memory/test_adaptive_retrieval_gate.py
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
    """Provider double returning a fixed search_results list."""

    def __init__(self, search_results):
        self._results = search_results

    def retrieve_memory(self, query):
        # Return a fresh copy so the manager can mutate freely.
        return MemoryResponse(
            success=True,
            search_results=[dict(r) for r in self._results],
        )

    def retrieve_memory_raw(self, query):
        return []


def _make_manager(adaptive_enabled, provider, alpha=1.0):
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
        m.gate_policy = LinUCBPolicy({"enabled": True, "alpha": alpha})
        m._gate_policy_mode = "linucb"
    else:
        m.gate_policy = NonePolicy()
        m._gate_policy_mode = "none"
    return m


def _retrieve_syscall(content="q", user_id="alex", k=10):
    q = MemoryQuery(
        operation_type="retrieve_memory",
        params={"content": content, "k": k, "user_id": user_id},
    )
    return MemorySyscall("AssistantAgent", q)


def _force_thresholds(m, sim=None, red=None, sim_arm=None):
    """Monkeypatch policy.select_threshold to force deterministic
    thresholds while returning real context vectors/arms. Returns a
    list recording (bandit_name,) calls.

    ``sim_arm`` optionally PINS the similarity_threshold arm index
    (and returns the real context for that arm), so a test can control
    which arm the per-arm bootstrap fail-open checks — otherwise the
    real (state-dependent) LinUCB argmax is used, which can change after
    an update and is not safe to rely on for a converged-arm assertion.
    """
    calls = []
    real = m.gate_policy.policy.select_threshold

    forced = {"similarity_threshold": sim, "redundancy_threshold": red}

    def spy(bandit_name, llm_core, task_type):
        value, arm, ctx = real(bandit_name, llm_core, task_type)
        calls.append(bandit_name)
        if bandit_name == "similarity_threshold" and sim_arm is not None:
            from aios.memory.policy import build_context_vector
            arm = sim_arm
            ctx = build_context_vector(llm_core, task_type)
        override = forced.get(bandit_name)
        if override is not None:
            return override, arm, ctx
        return value, arm, ctx

    m.gate_policy.policy.select_threshold = spy
    return calls


class FlagOffRetrieveRegressionTest(unittest.TestCase):
    def test_results_unchanged_when_disabled(self) -> None:
        results = [
            {"memory_id": "a", "content": "alpha", "similarity": 0.9},
            {"memory_id": "b", "content": "beta", "similarity": 0.1},
            {"memory_id": "c", "content": "alpha", "similarity": 0.85},
        ]
        m = _make_manager(adaptive_enabled=False,
                          provider=FakeProvider(results))
        resp = m.address_request(_retrieve_syscall())
        # Identical set / order / count to the provider's output —
        # low-sim 'b' and duplicate 'c' are NOT filtered when off.
        self.assertEqual(
            [r["memory_id"] for r in resp.search_results],
            ["a", "b", "c"],
        )
        # Frozen baseline: NonePolicy, no bandit, nothing tracked.
        self.assertEqual(m._gate_policy_mode, "none")
        self.assertFalse(hasattr(m.gate_policy, "policy"))
        self.assertEqual(m._pending_reward_decisions, {})


class FlagOnSimilarityGateTest(unittest.TestCase):
    def test_low_similarity_candidate_excluded(self) -> None:
        results = [
            {"memory_id": "a", "content": "alpha", "similarity": 0.9},
            {"memory_id": "b", "content": "beta", "similarity": 0.2},
        ]
        m = _make_manager(adaptive_enabled=True,
                          provider=FakeProvider(results))
        # Force similarity threshold 0.5, redundancy 0.99 (no dedup).
        calls = _force_thresholds(m, sim=0.5, red=0.99)
        # Avoid loading an embedding model in this test.
        m._pairwise_cosine = lambda a, b: 0.0

        resp = m.address_request(_retrieve_syscall())
        ids = [r["memory_id"] for r in resp.search_results]
        # 'b' (sim 0.2 < 0.5) dropped; 'a' (0.9) kept.
        self.assertEqual(ids, ["a"])
        self.assertIn("similarity_threshold", calls)

    def test_threshold_value_is_decisive(self) -> None:
        from aios.memory.policy import build_context_vector
        results = [
            {"memory_id": "a", "content": "x", "similarity": 0.45},
        ]
        # threshold 0.5 > 0.45 -> dropped. This is a TOTAL wipeout
        # (the only row is dropped), so it is honored ONLY once the
        # SELECTED arm is past its bootstrap window (per-arm gate);
        # otherwise the bootstrap fail-open would keep the row. Pin the
        # gate to arm 3 and validate THAT arm so the strict drop stands.
        m1 = _make_manager(True, FakeProvider(results))
        arm = 3
        m1.gate_policy.policy.update(
            "similarity_threshold", arm,
            build_context_vector(m1._latest_llm_core, ""), 1.0
        )
        _force_thresholds(m1, sim=0.5, red=0.99, sim_arm=arm)
        m1._pairwise_cosine = lambda a, b: 0.0
        r1 = m1.address_request(_retrieve_syscall())
        self.assertEqual(r1.search_results, [])
        # threshold 0.4 < 0.45 -> kept (partial keep; no wipeout).
        m2 = _make_manager(True, FakeProvider(results))
        _force_thresholds(m2, sim=0.4, red=0.99)
        m2._pairwise_cosine = lambda a, b: 0.0
        r2 = m2.address_request(_retrieve_syscall())
        self.assertEqual(
            [r["memory_id"] for r in r2.search_results], ["a"]
        )

    def test_bootstrap_failopen_vs_converged_wipeout(self) -> None:
        """Total wipeout fails open while the SELECTED arm is
        bootstrapping, then is honored once THAT arm has a learning
        signal (per-arm semantics)."""
        from aios.memory.policy import build_context_vector
        results = [
            {"memory_id": "a", "content": "x", "similarity": 0.45},
        ]
        arm = 3
        # Bootstrap (selected arm has 0 updates): wipeout at sim=0.5 ->
        # fail open, row survives so a creditable id reaches
        # report_reward.
        m_boot = _make_manager(True, FakeProvider(results))
        self.assertEqual(
            m_boot.gate_policy.policy.arm_update_count("similarity_threshold", arm),
            0,
        )
        _force_thresholds(m_boot, sim=0.5, red=0.99, sim_arm=arm)
        m_boot._pairwise_cosine = lambda a, b: 0.0
        r_boot = m_boot.address_request(_retrieve_syscall())
        self.assertEqual(
            [r["memory_id"] for r in r_boot.search_results], ["a"]
        )
        # Converged (selected arm >= BOOTSTRAP_MIN_UPDATES): same
        # wipeout -> honored, returns empty.
        m_conv = _make_manager(True, FakeProvider(results))
        m_conv.gate_policy.policy.update(
            "similarity_threshold", arm,
            build_context_vector(m_conv._latest_llm_core, ""), 1.0
        )
        _force_thresholds(m_conv, sim=0.5, red=0.99, sim_arm=arm)
        m_conv._pairwise_cosine = lambda a, b: 0.0
        r_conv = m_conv.address_request(_retrieve_syscall())
        self.assertEqual(r_conv.search_results, [])


class FlagOnRedundancyGateTest(unittest.TestCase):
    def test_near_duplicate_dropped(self) -> None:
        results = [
            {"memory_id": "a", "content": "the user likes python",
             "similarity": 0.9},
            {"memory_id": "b", "content": "the user likes python",
             "similarity": 0.85},  # near-duplicate of a
            {"memory_id": "c", "content": "the user drinks coffee",
             "similarity": 0.8},
        ]
        m = _make_manager(True, FakeProvider(results))
        # sim threshold low (keep all), redundancy 0.8.
        _force_thresholds(m, sim=0.0, red=0.8)
        # Deterministic pairwise: identical content -> 1.0 else 0.0.
        m._pairwise_cosine = (
            lambda x, y: 1.0 if x == y else 0.0
        )
        resp = m.address_request(_retrieve_syscall())
        ids = [r["memory_id"] for r in resp.search_results]
        # 'b' is a duplicate of 'a' (pairwise 1.0 > 0.8) -> dropped.
        # 'a' (higher-ranked) and 'c' (distinct) survive, order kept.
        self.assertEqual(ids, ["a", "c"])


class ReportRewardLoopTest(unittest.TestCase):
    def test_retrieve_then_report_reward_updates_and_cleans_up(
        self,
    ) -> None:
        # REWRITTEN in Subtask 17 for the current contract. The OLD test
        # drove ``address_request`` (the SYSCALL retrieve path) and
        # expected: (a) decisions recorded per surviving memory_id
        # ("a" and "b" each with 2 decisions), and (b) 4 updates each at
        # the FULL reward 1.0 (naive per-memory equal-credit). All three
        # assumptions are now stale:
        #   - S5/S7: the syscall retrieve path records NOTHING
        #     (record_decisions=False); only the ContextInjector pass is
        #     reward-eligible. So the reward loop is now driven through
        #     the injector pass with an __injector__{trial_id} key.
        #   - S1–S4 per-arm dedup: decisions are recorded ONCE per arm
        #     per trial (one similarity + one redundancy), NOT once per
        #     surviving memory — so 2 decisions total, not 4.
        #   - Equal-SPLIT (not full) reward: the trial reward is split
        #     across the decisions credited, so each update gets
        #     reward / n_decisions.
        #   - P1-A: the similarity decision is recorded only if its arm
        #     is past the bootstrap window, so we validate that arm first
        #     (this test is about the reward LOOP, not fail-open; the
        #     suppression itself is covered elsewhere).
        from aios.memory.policy import build_context_vector
        results = [
            {"memory_id": "a", "content": "alpha", "similarity": 0.9},
            {"memory_id": "b", "content": "beta", "similarity": 0.8},
        ]
        m = _make_manager(True, FakeProvider(results))
        sim_arm = 5
        calls = _force_thresholds(
            m, sim=0.0, red=0.99, sim_arm=sim_arm
        )  # keep both
        m._pairwise_cosine = lambda a, b: 0.0
        # Validate the similarity arm so P1-A records its decision.
        ctx = build_context_vector(m._latest_llm_core, "")
        m.gate_policy.policy.update("similarity_threshold", sim_arm, ctx, 1.0)

        # Drive the reward-eligible INJECTOR pass (not the syscall path).
        q = MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": "q", "k": 10, "user_id": "alex",
                    "trial_id": "t1"},
        )
        kept_rows = m._apply_retrieval_policy(
            [dict(r) for r in results], q, record_decisions=True,
            decision_key_kind="injector",
        )
        kept = [r["memory_id"] for r in kept_rows]
        self.assertEqual(kept, ["a", "b"])  # both kept (sim 0.0)

        # Per-arm dedup: exactly ONE similarity + ONE redundancy decision
        # recorded under the injector key (NOT per-memory, NOT per mid).
        key = MemoryManager._injector_reward_key("t1")
        self.assertIn(key, m._pending_reward_decisions)
        decs = m._pending_reward_decisions[key]
        # Subtask 6: ledger stores GateDecision objects; the bandit
        # name is the first element of the preserved handle tuple.
        self.assertEqual(
            sorted(d.handle[0] for d in decs),
            ["redundancy_threshold", "similarity_threshold"],
        )
        # Decisions are NOT keyed by memory_id.
        self.assertNotIn("a", m._pending_reward_decisions)
        self.assertNotIn("b", m._pending_reward_decisions)

        # Spy on policy.update to verify the reward loop.
        updates = []
        real_update = m.gate_policy.policy.update

        def update_spy(bandit_name, arm_index, ctx, reward):
            updates.append((bandit_name, arm_index, reward))
            return real_update(bandit_name, arm_index, ctx, reward)

        m.gate_policy.policy.update = update_spy

        m.report_reward(["a", "b"], 1.0, {"trial_id": "t1"})

        # 2 decisions (one per arm) -> 2 updates, each at the SPLIT
        # reward 1.0 / 2 = 0.5 (equal-split, not the full 1.0).
        self.assertEqual(len(updates), 2)
        for _, _, reward in updates:
            self.assertAlmostEqual(reward, 0.5)
        bandits_updated = {u[0] for u in updates}
        self.assertEqual(
            bandits_updated,
            {"similarity_threshold", "redundancy_threshold"},
        )

        # Cleanup: consumed injector-key entry removed.
        self.assertEqual(m._pending_reward_decisions, {})

    def test_report_reward_unknown_memory_id_noop(self) -> None:
        m = _make_manager(True, FakeProvider([]))
        # No decisions recorded; must not raise and must update nothing.
        updates = []
        m.gate_policy.policy.update = (
            lambda *a, **k: updates.append(a)
        )
        m.report_reward(["ghost"], 1.0, {})
        self.assertEqual(updates, [])
        self.assertEqual(m._pending_reward_decisions, {})

    def test_report_reward_noop_when_disabled(self) -> None:
        m = _make_manager(adaptive_enabled=False,
                          provider=FakeProvider([]))
        # policy is None; must be a safe no-op.
        m.report_reward(["a"], 1.0, {})  # should not raise
        # NonePolicy: no bandit, safe no-op reward.
        self.assertFalse(hasattr(m.gate_policy, "policy"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

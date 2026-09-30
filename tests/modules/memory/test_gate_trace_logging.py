"""Isolation tests for the opt-in gate/decision/injection TRACE logging
(memory.gate_trace.enabled, Subtask 12).

The load-bearing guarantee is that the flag is PURELY ADDITIVE: with it
OFF (the default), NO trace line is emitted and every admit/reject
decision, bandit update, and _pending_reward_decisions entry is identical
to a manager built without the trace machinery. With it ON, the same
decisions/bandit state are produced (behavior unchanged) and each new
trace line type appears.

These tests build a ``MemoryManager`` via ``__new__`` + manual wiring
(mirroring test_adaptive_novelty_gate.py) so they need no ConfigManager,
provider factory, or scheduler, and no kernel start. They exercise the
WRITE_TRACE (novelty gate / recorded / reject) and REWARD_TRACE paths.
The GATE_TRACE (retrieve) and INJECTOR_TRACE paths are additionally
exercised end-to-end by scripts/../golden_s12 (see MANIFEST); here we
assert the flag-toggle invariants that matter for byte-identical-off.

Run standalone:
    python tests/modules/memory/test_gate_trace_logging.py
"""
from __future__ import annotations

import logging
import os
import sys
import unittest
from collections import OrderedDict, defaultdict, deque

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import random

from cerebrum.memory.apis import MemoryQuery, MemoryResponse

from aios.memory.manager import MemoryManager
from aios.memory.policy import PolicyManager
from aios.memory.write_barrier import MemoryWriteBarrier
from aios.syscall.memory import MemorySyscall


class FakeProvider:
    def __init__(self, probe_similarities=None):
        self.added = []
        self.probe_similarities = list(probe_similarities or [])
        self._counter = 0

    def add_memory(self, memory_note):
        self._counter += 1
        mid = memory_note.id or f"mem{self._counter}"
        self.added.append((memory_note.content, mid))
        return MemoryResponse(success=True, memory_id=mid)

    def retrieve_memory(self, query):
        results = [
            {"content": f"existing-{i}", "similarity": s,
             "metadata": {"memory_type": "profile"}}
            for i, s in enumerate(self.probe_similarities)
        ]
        return MemoryResponse(success=True, search_results=results)

    def retrieve_memory_raw(self, query):
        return []


def _make_manager(gate_trace, provider, sample_rate=0.15,
                  sample_seed=42):
    from aios.memory.gating import LinUCBPolicy
    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    m._known_user_ids = OrderedDict()
    m.provider = provider
    m.barrier = MemoryWriteBarrier(config={"enabled": False})
    m._gate_trace_enabled = gate_trace
    m._mem0_native_mode = False
    m._latest_llm_core = "gpt-4o"
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    # Subtask 6: the bandit + reject state now lives on the LinUCB gate
    # policy. Build it with the same reject sample rate / seed the test
    # previously set directly on the manager, and thread the trace flag
    # into the policy (the manager does this in __init__; here we build
    # via __new__ so we set it explicitly).
    m.gate_policy = LinUCBPolicy({
        "enabled": True, "alpha": 1.0, "reject_reward": 2.0,
        "reject_reward_sample_rate": sample_rate,
        "reject_reward_sample_seed": sample_seed,
    })
    m._gate_policy_mode = "linucb"
    m.gate_policy._gate_trace_enabled = gate_trace
    return m


def _add(content, mid, user_id="alex", memory_type="profile"):
    q = MemoryQuery(
        operation_type="add_memory",
        params={"content": content, "memory_id": mid,
                "metadata": {"user_id": user_id,
                             "memory_type": memory_type}},
    )
    return MemorySyscall("ProfileAgent", q)


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage())


def _bandit_state(m):
    out = {}
    for bn in ("novelty_threshold", "similarity_threshold",
               "redundancy_threshold"):
        b = m.gate_policy.policy._bandits[bn]
        out[bn] = (
            b.update_count,
            tuple(b._arm_update_counts),
            tuple(round(float(x.sum()), 8) for x in b._b),
        )
    return out


# Candidates: 2 admits (novel) + 2 rejects (redundant), fixed order.
_SCENARIO = [
    ("alpha content", "m1", "profile", [0.0]),      # admit (empty-ish)
    ("beta content", "m2", "task_context", [0.0]),  # admit
    ("gamma dup", "m3", "profile", [0.99]),         # reject
    ("delta dup", "m4", "task_context", [0.98]),    # reject
]


def _run_scenario(gate_trace):
    """Run the fixed scenario; return (admits, bandit_state, pending,
    captured_msgs)."""
    cap = _Capture()
    # Subtask 6: WRITE_TRACE novelty/reject lines now come from the
    # LinUCB gate policy (aios.memory.gating.linucb_policy) while
    # WRITE_TRACE recorded / REWARD_TRACE come from the manager. Capture
    # on the shared ancestor logger so both propagate to our handler.
    lg = logging.getLogger("aios.memory")
    prev = lg.level
    lg.setLevel(logging.DEBUG)
    lg.addHandler(cap)
    try:
        admits = []
        for content, mid, mtype, sims in _SCENARIO:
            prov = _mgr.provider
            prov.probe_similarities = sims
            resp = _mgr.address_request(_add(content, mid, "alex", mtype))
            admits.append(resp.memory_id)
        # report_reward: one real admitted id + one nonexistent
        _mgr.report_reward(
            memory_ids_involved=[a for a in admits if a] + ["ghost"],
            reward_value=4.0, trial_metadata={"trial_id": "t1"},
        )
        return admits, _bandit_state(_mgr), dict(_mgr._pending_reward_decisions), list(cap.msgs)
    finally:
        lg.removeHandler(cap)
        lg.setLevel(prev)


# Module-level manager handle reused within a single _run_scenario call.
_mgr = None


def _fresh_run(gate_trace):
    global _mgr
    _mgr = _make_manager(gate_trace, FakeProvider())
    return _run_scenario(gate_trace)


class GateTraceFlagTest(unittest.TestCase):
    def test_flag_off_emits_no_trace_lines(self):
        _admits, _bandit, _pending, msgs = _fresh_run(gate_trace=False)
        for tag in ("GATE_TRACE", "INJECTOR_TRACE", "WRITE_TRACE",
                    "REWARD_TRACE"):
            self.assertFalse(
                any(tag in msg for msg in msgs),
                f"flag-off emitted a {tag} line",
            )

    def test_flag_on_off_same_decisions_and_bandit(self):
        off_admits, off_bandit, off_pending, _ = _fresh_run(False)
        on_admits, on_bandit, on_pending, _ = _fresh_run(True)
        self.assertEqual(off_admits, on_admits,
                         "admit/reject decisions differ with the flag")
        self.assertEqual(off_bandit, on_bandit,
                         "bandit state differs with the flag on")
        self.assertEqual(off_pending, on_pending,
                         "_pending_reward_decisions differ with the flag")

    def test_flag_on_emits_expected_line_types(self):
        _admits, _bandit, _pending, msgs = _fresh_run(gate_trace=True)
        blob = "\n".join(msgs)
        self.assertIn("WRITE_TRACE novelty_gate", blob)
        self.assertIn("WRITE_TRACE recorded", blob)
        self.assertIn("WRITE_TRACE reject", blob)
        # NOTE (Subtask 6 refactor gap — reported, intentionally left
        # failing rather than weakened): the per-update
        # "REWARD_TRACE bandit=..." line was emitted by the OLD
        # MemoryManager.report_reward (added in 851e6a2). The refactor
        # moved the reward-credit loop into LinUCBPolicy.update, which
        # does NOT re-emit this trace line, so the diagnostic was dropped.
        # The golden-equivalence test does not cover opt-in TRACE lines,
        # so it did not catch this. Restoring it requires a one-line
        # change in aios/ (out of scope for this test-only task).
        self.assertIn("REWARD_TRACE bandit", blob)
        self.assertIn("REWARD_TRACE unmatched id=ghost", blob)
        # both subsample outcomes are representable; at least one reject
        # trace line exists (IN or OUT).
        self.assertTrue(
            any("subsample_fired=" in m for m in msgs),
        )


class InjectorEmptyPathTraceTest(unittest.TestCase):
    """Each of the four injector empty-result early returns fires its
    INJECTOR_TRACE line under the flag, and NONE fires with the flag off
    (behavior — the (query, diagnostics) return — is unchanged either
    way). Uses a fake provider returning controlled score/metadata so
    each branch is hit deterministically.
    """

    def _injector(self, gate_trace, results):
        from aios.memory.context_injector import ContextInjector
        prov = FakeProvider()

        # ContextInjector calls memory_manager.provider.retrieve_memory
        # and the barrier helpers; wire a minimal manager double.
        class _MM:
            def __init__(self, p, gt):
                self.provider = p
                self._gate_trace_enabled = gt

        # Patch the injector's own retrieval to return our controlled
        # candidates by monkeypatching the provider.
        class _Prov:
            def __init__(self, res):
                self._res = res

            def retrieve_memory(self, q):
                return MemoryResponse(success=True,
                                      search_results=list(self._res))

            def retrieve_memory_raw(self, q):
                return MemoryResponse(success=True, search_results=[])
        mm = _MM(_Prov(results), gate_trace)
        cfg = {"auto_inject": True, "max_injected_memories": 10,
               "relevance_threshold": 0.5, "max_memory_tokens": 2000}
        ci = ContextInjector(mm, cfg)
        return ci, mm

    def _run(self, results, gate_trace, cfg_over=None,
             user_id="alex", agent="assistant_agent"):
        from aios.memory.context_injector import ContextInjector
        from cerebrum.llm.apis import LLMQuery

        class _Prov:
            def retrieve_memory(self, q):
                return MemoryResponse(success=True,
                                      search_results=list(results))

            def retrieve_memory_raw(self, q):
                return MemoryResponse(success=True, search_results=[])

        from aios.memory.gating import NonePolicy

        class _MM:
            provider = _Prov()
            _gate_trace_enabled = gate_trace
            # Subtask 6: injector consults mm._gates_active() +
            # mm.gate_policy. No gate flags here -> NonePolicy, gates
            # inactive, so the injector's retrieve gate is a no-op
            # pass-through (after_gate == candidates) and these tests
            # exercise only the fixed-filter empty branches.
            gate_policy = NonePolicy()
            _gate_policy_mode = "none"

            def __init__(self):
                pass

            def _gates_active(self):
                return False
        mm = _MM()
        cfg = {"auto_inject": True, "max_injected_memories": 10,
               "relevance_threshold": 0.5, "max_memory_tokens": 2000}
        if cfg_over:
            cfg.update(cfg_over)
        ci = ContextInjector(mm, cfg)
        cap = _Capture()
        lg = logging.getLogger("aios.memory.context_injector")
        prev = lg.level
        lg.setLevel(logging.DEBUG)
        lg.addHandler(cap)
        try:
            lq = LLMQuery(
                llms=[{"name": "gpt-4o", "backend": "openai"}],
                messages=[{"role": "user", "content": "q"}],
                action_type="chat")
            q2, diag = ci.inject(agent, lq, user_id=user_id,
                                 trial_id="t1")
            return diag, list(cap.msgs)
        finally:
            lg.removeHandler(cap)
            lg.setLevel(prev)

    def test_relevance_empty_branch(self):
        # all scores below relevance_threshold=0.5 -> relevance-empty.
        res = [{"content": "c", "score": 0.1, "memory_id": "x",
                "metadata": {"user_id": "alex", "owner_agent":
                             "assistant_agent", "memory_type": "profile",
                             "sharing_policy": "shared"}}]
        diag_off, off = self._run(res, gate_trace=False)
        diag_on, on = self._run(res, gate_trace=True)
        self.assertEqual(diag_off["injected_count"], 0)
        self.assertEqual(diag_on["injected_count"], 0)
        self.assertFalse(any("INJECTOR_TRACE" in m for m in off))
        self.assertTrue(any("INJECTOR_TRACE" in m for m in on))

    def test_user_filter_empty_branch(self):
        # score passes relevance, but metadata user_id != resolved id.
        res = [{"content": "c", "score": 0.9, "memory_id": "x",
                "metadata": {"user_id": "OTHER", "owner_agent":
                             "assistant_agent", "memory_type": "profile",
                             "sharing_policy": "shared"}}]
        diag_off, off = self._run(res, gate_trace=False)
        diag_on, on = self._run(res, gate_trace=True)
        self.assertEqual(diag_off["injected_count"], 0)
        self.assertEqual(diag_on["injected_count"], 0)
        self.assertFalse(any("INJECTOR_TRACE" in m for m in off))
        self.assertTrue(any("after_user_filter=0" in m for m in on))

    def test_sharing_empty_branch(self):
        # passes relevance + user filter, but foreign owner + private.
        res = [{"content": "c", "score": 0.9, "memory_id": "x",
                "metadata": {"user_id": "alex", "owner_agent":
                             "other_agent", "memory_type": "profile",
                             "sharing_policy": "private"}}]
        diag_off, off = self._run(res, gate_trace=False)
        diag_on, on = self._run(res, gate_trace=True)
        self.assertEqual(diag_off["injected_count"], 0)
        self.assertEqual(diag_on["injected_count"], 0)
        self.assertFalse(any("INJECTOR_TRACE" in m for m in off))
        self.assertTrue(any("after_sharing=0" in m for m in on))

    def test_after_budget_empty_branch(self):
        # passes all filters but token budget 0 truncates all.
        res = [{"content": "c" * 500, "score": 0.9, "memory_id": "x",
                "metadata": {"user_id": "alex", "owner_agent":
                             "assistant_agent", "memory_type": "profile",
                             "sharing_policy": "shared"}}]
        diag_off, off = self._run(res, gate_trace=False,
                                  cfg_over={"max_memory_tokens": 0})
        diag_on, on = self._run(res, gate_trace=True,
                                cfg_over={"max_memory_tokens": 0})
        self.assertEqual(diag_off["injected_count"], 0)
        self.assertEqual(diag_on["injected_count"], 0)
        self.assertFalse(any("INJECTOR_TRACE" in m for m in off))
        self.assertTrue(any("after_token_budget=0" in m for m in on))

    def test_injector_trace_includes_after_gate_stage(self):
        # The INJECTOR_TRACE stage line must now carry an ``after_gate``
        # token (Subtask 2). With no gate flags on the manager double,
        # the gate is a no-op pass-through, so after_gate == candidates.
        res = [{"content": "c", "score": 0.9, "memory_id": "x",
                "metadata": {"user_id": "alex", "owner_agent":
                             "assistant_agent", "memory_type": "profile",
                             "sharing_policy": "shared"}}]
        _diag_on, on = self._run(res, gate_trace=True)
        stage_lines = [
            m for m in on
            if "INJECTOR_TRACE agent=" in m and "candidates=" in m
        ]
        self.assertTrue(stage_lines, "no INJECTOR_TRACE stage line emitted")
        self.assertTrue(
            all("after_gate=" in m for m in stage_lines),
            "INJECTOR_TRACE stage line missing after_gate token",
        )
        # after_gate sits between candidates and after_relevance.
        line = stage_lines[0]
        self.assertLess(
            line.index("candidates="), line.index("after_gate="),
            "after_gate must appear after candidates",
        )
        self.assertLess(
            line.index("after_gate="), line.index("after_relevance="),
            "after_gate must appear before after_relevance",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

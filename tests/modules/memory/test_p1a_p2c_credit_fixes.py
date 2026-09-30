"""Unit tests for the Subtask 16 credit fixes: P1-A and P2-C.

These target the two mechanisms added in Subtask 16 (see DESIGN_S15.md
§5 and MANIFEST §S16), independently of the pre-existing suites they
also perturbed (which are rewritten in Subtask 17):

P1-A — similarity fail-open credit SUPPRESSION.
    In ``_apply_retrieval_policy`` (the reward-eligible injector pass),
    the similarity decision is recorded ONLY when the selected
    ``similarity_threshold`` arm is past its bootstrap window
    (``arm_update_count >= BOOTSTRAP_MIN_UPDATES``). While the arm is
    still bootstrapping — the same ``fail_open`` condition logged on the
    S14 similarity select event — the similarity decision is NOT
    recorded, so the arm earns neither credit nor blame for a retained
    set it did not effectively decide. The REDUNDANCY decision on the
    same trial is recorded regardless (redundancy has no fail-open
    branch). Filtering (which rows survive) is UNCHANGED by P1-A; only
    credit RECORDING changes.

    NOTE ON SCOPE (surfaced in Subtask 17, flagged in MANIFEST §S17):
    the shipped guard keys on the SELECT-time ``fail_open`` condition
    (``arm_update_count < BOOTSTRAP_MIN_UPDATES``), so it suppresses the
    similarity decision on EVERY trial where the selected arm is still
    bootstrapping — not only on trials where a total wipeout was
    actually kept. These tests assert that SHIPPED behavior. Whether the
    guard should instead fire only on an actual kept-wipeout is a
    design question recorded for Ryan in §S17; it is deliberately not
    changed here.

P2-C — decisive-weighted novelty reward ZEROING.
    In ``report_reward`` (and the inline reject path), a
    ``novelty_threshold`` decision whose ``decisive`` flag is False (a
    forced/bootstrap admit, an empty-store admit whose max_sim is
    outside the arm grid, or a reject) applies reward 0.0 to
    ``policy.update`` — the bandit learns nothing from a decision its
    arm did not actually make. The decision is STILL replayed and STILL
    logged (as a reward event), but with the APPLIED value (0.0), so the
    trial log matches bandit state. Crucially P2-C ZEROES the reward but
    still CALLS ``update`` (so ``arm_update_count`` increments) — the
    opposite of P1-A, which SKIPS recording entirely.

Managers are built via ``__new__`` + manual wiring (mirroring the other
memory suites): no ConfigManager, provider factory, or scheduler. A
``select_threshold`` spy pins arms deterministically; ``_pairwise_cosine``
is stubbed to avoid loading an embedding model.

Run standalone (needs the cerebrum SDK from the venv):

    .venv/bin/python tests/modules/memory/test_p1a_p2c_credit_fixes.py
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
from aios.memory.policy import (
    PolicyManager,
    build_context_vector,
    JUDGE_MAX_SCORE,
)
from aios.memory.gating import LinUCBPolicy
from aios.memory.write_barrier import MemoryWriteBarrier
from aios.syscall.memory import MemorySyscall


LLM = "gpt-4o"
TASK = "profile"
TRIAL = "trial-1"
NOV_ACTS = [0.1, 0.2, 0.3, 0.4, 0.50, 0.59, 0.68, 0.77, 0.86, 0.95]


class _RecordingLogger:
    """Captures log_reward calls so P2-C's applied (post-zeroing) value
    can be asserted against what the bandit actually learned."""

    def __init__(self):
        self.rewards = []   # list of dicts

    def log_select(self, *a, **k):
        pass

    def log_reward(self, trial_id, bandit, arm_index, reward,
                   memory_id, task_type=None, forced=None,
                   decisive=None, counterfactual=None):
        # Subtask 18c: accept the new ``counterfactual`` kwarg (V3
        # kept-wipeout marker on similarity reward events). Recorded so
        # tests can assert it.
        self.rewards.append(
            {
                "bandit": bandit, "arm_index": arm_index,
                "reward": reward, "memory_id": memory_id,
                "forced": forced, "decisive": decisive,
                "counterfactual": counterfactual,
            }
        )


def _adaptive_manager(logger=None):
    from aios.memory.gating import LinUCBPolicy
    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    m._known_user_ids = OrderedDict()
    m.provider = None
    m.barrier = MemoryWriteBarrier(config={"enabled": False})
    m._latest_llm_core = LLM
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    m._gate_trace_enabled = False
    m._mem0_native_mode = False
    m.gate_policy = LinUCBPolicy({"enabled": True, "alpha": 1.0})
    m._gate_policy_mode = "linucb"
    # The policy owns the trial logger now; wire the test's recording
    # logger onto it so reward events are captured.
    m.gate_policy.policy_logger = logger
    m._pairwise_cosine = lambda a, b: 0.0
    return m


def _retrieve_query(trial_id=TRIAL):
    params = {
        "content": "q", "k": 20, "user_id": "u1", "memory_type": TASK,
    }
    if trial_id is not None:
        params["trial_id"] = trial_id
    return MemoryQuery(operation_type="retrieve_memory", params=params)


def _rows(n=2, sim=0.5):
    return [
        {"memory_id": f"m{i}", "content": f"row {i}", "similarity": sim}
        for i in range(n)
    ]


def _pin_retrieve(m, *, sim, sim_arm, red=0.99, red_arm=0):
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


def _decisions_under(m, key):
    return m._pending_reward_decisions.get(key, [])


# --------------------------------------------------------------------------
# P1-A V3 — similarity kept-wipeout counterfactual (Subtask 18c)
#
# REWRITTEN in Subtask 18c from the S16/S17 "suppression" contract to the
# V3 "record-as-counterfactual" contract. The OLD tests asserted the
# similarity decision was NOT recorded whenever the selected arm was
# bootstrapping (the shipped-guard suppression). V3 replaces that: the
# similarity decision is ALWAYS recorded, but a KEPT-WIPEOUT (the
# fail-open actually fired) is marked counterfactual and replayed at
# reward 0.0 — so the cold arm still gets an update (escapes the deadlock,
# S18a/S18b) but earns nothing for a filter that never ran. NEW asserted
# behaviors vs S17: (1) a kept-wipeout NOW records the similarity decision
# (S17 asserted it did not); (2) the counterfactual reward is 0.0 while
# the arm's update_count still increments; (3) a non-wipeout bootstrapping
# arm now records+earns normally (S17 suppressed it).
# --------------------------------------------------------------------------
class P1AKeptWipeoutCounterfactualTest(unittest.TestCase):

    def _apply_injector(self, m, rows, query):
        """Drive the reward-eligible injector pass (the only retrieve
        gate that records credit, S5/S7)."""
        return m._apply_retrieval_policy(
            rows, query, record_decisions=True,
            decision_key_kind="injector",
        )

    def test_kept_wipeout_records_similarity_as_counterfactual(self):
        """A kept-wipeout (cold arm, every row below threshold, fail-open
        keeps them) NOW records the similarity decision marked
        counterfactual (NEW vs S17, which suppressed it). On reward, the
        similarity arm is updated with reward 0.0 (no mis-attribution)
        but its update_count increments (escapes the bootstrap window);
        the redundancy decision is recorded and rewarded normally."""
        logger = _RecordingLogger()
        m = _adaptive_manager(logger)
        # Cold sim arm 9 (0.95); rows at 0.5 => all dropped => fail-open
        # keeps them (arm 9 has 0 updates) => kept-wipeout.
        _pin_retrieve(m, sim=0.95, sim_arm=9, red=0.99, red_arm=0)
        out = self._apply_injector(m, _rows(2, sim=0.5), _retrieve_query())
        self.assertEqual(len(out), 2)  # filtering unchanged (kept)

        key = MemoryManager._injector_reward_key(TRIAL)
        decs = _decisions_under(m, key)
        bandits = sorted(d.handle[0] for d in decs)
        # V3: BOTH recorded (S17 would have had only redundancy).
        self.assertEqual(
            bandits, ["redundancy_threshold", "similarity_threshold"]
        )
        sim_dec = [d for d in decs if d.handle[0] == "similarity_threshold"][0]
        # 5th element is the counterfactual marker, True on a kept-wipeout.
        self.assertIs(sim_dec.handle[4], True)

        sim_before = m.gate_policy.policy.arm_update_count("similarity_threshold", 9)
        red_before = m.gate_policy.policy.arm_update_count("redundancy_threshold", 0)
        m.report_reward([], 5.0, {"trial_id": TRIAL})  # HIGH reward
        # Similarity arm updated (escapes bootstrap) ...
        self.assertEqual(
            m.gate_policy.policy.arm_update_count("similarity_threshold", 9),
            sim_before + 1,
        )
        # ... but at reward 0.0 (counterfactual), logged as such.
        sim_rew = [r for r in logger.rewards
                   if r["bandit"] == "similarity_threshold"]
        self.assertEqual(len(sim_rew), 1)
        self.assertEqual(sim_rew[0]["reward"], 0.0)
        self.assertIs(sim_rew[0]["counterfactual"], True)
        # Redundancy updated normally at a nonzero split.
        self.assertEqual(
            m.gate_policy.policy.arm_update_count("redundancy_threshold", 0),
            red_before + 1,
        )
        red_rew = [r for r in logger.rewards
                   if r["bandit"] == "redundancy_threshold"]
        self.assertGreater(red_rew[0]["reward"], 0.0)
        self.assertIsNone(red_rew[0]["counterfactual"])

    def test_bootstrapping_arm_non_wipeout_records_and_earns(self):
        """A NON-wipeout trial on a still-bootstrapping arm (0 updates)
        NOW records the similarity decision AND earns the real reward
        (NEW vs S17, which suppressed any bootstrapping-arm decision).
        The decision is marked counterfactual=False."""
        logger = _RecordingLogger()
        m = _adaptive_manager(logger)
        # Cold sim arm 0 (0.0) keeps all rows (0.5 >= 0.0): NOT a wipeout.
        _pin_retrieve(m, sim=0.0, sim_arm=0, red=0.99, red_arm=0)
        out = self._apply_injector(m, _rows(2, sim=0.5), _retrieve_query())
        self.assertEqual(len(out), 2)
        key = MemoryManager._injector_reward_key(TRIAL)
        decs = _decisions_under(m, key)
        sim_dec = [d for d in decs if d.handle[0] == "similarity_threshold"][0]
        self.assertIs(sim_dec.handle[4], False)  # not a counterfactual

        sim_before = m.gate_policy.policy.arm_update_count("similarity_threshold", 0)
        m.report_reward([], 5.0, {"trial_id": TRIAL})
        self.assertEqual(
            m.gate_policy.policy.arm_update_count("similarity_threshold", 0),
            sim_before + 1,
        )
        sim_rew = [r for r in logger.rewards
                   if r["bandit"] == "similarity_threshold"]
        # Real (nonzero) reward — NOT zeroed; not counterfactual.
        self.assertGreater(sim_rew[0]["reward"], 0.0)
        self.assertIsNone(sim_rew[0]["counterfactual"])

    def test_converged_wipeout_is_not_counterfactual(self):
        """A true wipeout by a CONVERGED arm (arm_updates >=
        BOOTSTRAP_MIN_UPDATES) is NOT a fail-open (the set is honored/
        emptied), so its similarity decision is recorded with
        counterfactual=False and rewarded normally. Confirms the
        counterfactual marker keys on the ACTUAL kept-wipeout, not on the
        arm's bootstrap state."""
        m = _adaptive_manager()
        ctx = _pin_retrieve(m, sim=0.95, sim_arm=9, red=0.99)
        for _ in range(max(LinUCBPolicy.BOOTSTRAP_MIN_UPDATES, 2)):
            m.gate_policy.policy.update("similarity_threshold", 9, ctx, 5.0)
        # All rows 0.5 < 0.95 => wipeout; converged => honored (emptied).
        out = self._apply_injector(m, _rows(2, sim=0.5),
                                   _retrieve_query())
        self.assertEqual(out, [])
        key = MemoryManager._injector_reward_key(TRIAL)
        decs = _decisions_under(m, key)
        sim_dec = [d for d in decs if d.handle[0] == "similarity_threshold"][0]
        # Honored wipeout is NOT a kept-wipeout => not counterfactual.
        self.assertIs(sim_dec.handle[4], False)

    def test_static_path_never_records_smoke(self):
        """Smoke: the static/tuned gate path
        (_apply_static_retrieval_policy) records no decisions and never
        enters the P1-A block, so a static-only manager stays reward-
        inert."""
        from aios.memory.gating import StaticPolicy
        m = _adaptive_manager()
        # Swap in a StaticPolicy: the unified _apply_retrieval_policy
        # dispatches to it (the old _apply_static_retrieval_policy method
        # is gone), and static records no reward decisions.
        m.gate_policy = StaticPolicy({
            "enabled": True,
            "similarity_threshold": 0.0,
            "redundancy_threshold": 0.99,
        })
        m._gate_policy_mode = "static"
        out = m._apply_retrieval_policy(
            _rows(2), _retrieve_query(), record_decisions=False
        )
        self.assertEqual(len(out), 2)  # keeps rows (sim 0.0)
        self.assertEqual(m._pending_reward_decisions, {})


# --------------------------------------------------------------------------
# V3 no-side-channel guarantees (Subtask 18c, NEW): the similarity bandit
# must never change except via a report_reward replay of a recorded
# decision. Two paths must be inert: the audit/syscall retrieve
# (record_decisions=False), and any trial whose report_reward never
# arrives. Both matter because V3 defers the counterfactual update to
# report_reward — it must NOT slip in inline.
# --------------------------------------------------------------------------
class V3NoSideChannelTest(unittest.TestCase):

    def _bandit_totals(self, m):
        return {
            b: m.gate_policy.policy.update_count(b)
            for b in ("similarity_threshold", "redundancy_threshold",
                      "novelty_threshold")
        }

    def test_audit_path_record_decisions_false_records_and_updates_nothing(
        self,
    ):
        """record_decisions=False (the syscall/audit retrieve path,
        S5/S7) must record NO decision and update NO bandit — even on a
        kept-wipeout, where V3 would otherwise mark a counterfactual."""
        m = _adaptive_manager()
        _pin_retrieve(m, sim=0.95, sim_arm=9, red=0.99)  # would wipeout
        before = self._bandit_totals(m)
        out = m._apply_retrieval_policy(
            _rows(2, sim=0.5), _retrieve_query(),
            record_decisions=False,   # audit path
        )
        self.assertEqual(len(out), 2)  # fail-open still KEEPS rows
        self.assertEqual(m._pending_reward_decisions, {})  # nothing recorded
        self.assertEqual(self._bandit_totals(m), before)   # no update

    def test_no_report_reward_leaves_bandit_unchanged(self):
        """A kept-wipeout on the injector path records a counterfactual
        decision, but the similarity bandit must stay UNCHANGED until (and
        unless) report_reward arrives — the V3 update is deferred, never
        inline."""
        m = _adaptive_manager()
        _pin_retrieve(m, sim=0.95, sim_arm=9, red=0.99)
        before = self._bandit_totals(m)
        m._apply_retrieval_policy(
            _rows(2, sim=0.5), _retrieve_query(),
            record_decisions=True, decision_key_kind="injector",
        )
        # Decision recorded ...
        key = MemoryManager._injector_reward_key(TRIAL)
        self.assertIn(key, m._pending_reward_decisions)
        # ... but NO bandit update happened (no report_reward yet).
        self.assertEqual(self._bandit_totals(m), before)
        # Only after report_reward does the (counterfactual) update land.
        m.report_reward([], 5.0, {"trial_id": TRIAL})
        self.assertEqual(
            m.gate_policy.policy.update_count("similarity_threshold"),
            before["similarity_threshold"] + 1,
        )


# --------------------------------------------------------------------------
# P2-C — decisive-weighted novelty reward zeroing
# --------------------------------------------------------------------------
class FakeAddProvider:
    """Provider double for the novelty add path. Returns controllable
    probe results so admit/reject and has_type are deterministic."""

    def __init__(self, probe_results):
        self.added = []
        self._probe = probe_results

    def add_memory(self, note):
        self.added.append((note.content, note.id))
        return MemoryResponse(success=True, memory_id=note.id)

    def retrieve_memory(self, query):
        return MemoryResponse(
            success=True,
            search_results=[dict(r) for r in self._probe],
        )

    def retrieve_memory_raw(self, query):
        return []


def _add_manager(provider, logger=None):
    from aios.memory.gating import LinUCBPolicy
    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    m._known_user_ids = OrderedDict()
    m.provider = provider
    m.barrier = MemoryWriteBarrier(config={"enabled": False})
    m._latest_llm_core = LLM
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    m._gate_trace_enabled = False
    m._mem0_native_mode = False
    m.gate_policy = LinUCBPolicy({"enabled": True, "alpha": 1.0})
    m._gate_policy_mode = "linucb"
    m.gate_policy.policy_logger = logger
    return m


def _add_syscall(content, mid, mtype=TASK, user="u1"):
    q = MemoryQuery(
        operation_type="add_memory",
        params={
            "content": content, "memory_id": mid,
            "metadata": {"user_id": user, "memory_type": mtype},
        },
    )
    return MemorySyscall("ProfileAgent", q)


def _pin_novelty(m, threshold, arm):
    ctx = build_context_vector(LLM, TASK)
    real = m.gate_policy.policy.select_threshold

    def spy(bandit_name, llm_core, task_type):
        if bandit_name == "novelty_threshold":
            return threshold, arm, ctx
        return real(bandit_name, llm_core, task_type)

    m.gate_policy.policy.select_threshold = spy
    return ctx


class P2CDecisiveRewardTest(unittest.TestCase):

    def _spy_update(self, m):
        applied = []
        real = m.gate_policy.policy.update

        def spy(bandit_name, arm_index, ctx, reward):
            applied.append((bandit_name, arm_index, reward))
            return real(bandit_name, arm_index, ctx, reward)

        m.gate_policy.policy.update = spy
        return applied

    def test_decisive_true_applies_real_reward(self):
        """An arm-decided admit (not forced, max_sim inside the grid)
        is decisive=True => report_reward applies the real split reward
        to the novelty bandit (nonzero)."""
        logger = _RecordingLogger()
        # Existing same-type memory so has_type=True (no bootstrap
        # force-admit); max_sim 0.3 in [0.1,0.95); threshold 0.6 > 0.3
        # => arm-decided admit, decisive=True.
        provider = FakeAddProvider(
            [{"content": "prior", "similarity": 0.3,
              "metadata": {"memory_type": TASK}}]
        )
        m = _add_manager(provider, logger)
        _pin_novelty(m, threshold=0.6, arm=4)
        applied = self._spy_update(m)

        resp = m.address_request(_add_syscall("novel", "mem1"))
        self.assertEqual(resp.memory_id, "mem1")  # admitted
        decs = m._pending_reward_decisions["mem1"]
        self.assertEqual(decs[0].handle[0], "novelty_threshold")
        self.assertIs(decs[0].handle[7], True)  # decisive flag

        m.report_reward(["mem1"], 4.0, {"trial_id": TRIAL})
        nov = [a for a in applied if a[0] == "novelty_threshold"]
        self.assertEqual(len(nov), 1)
        self.assertGreater(nov[0][2], 0.0)  # real reward, not zeroed
        # Logged reward == applied reward (both nonzero).
        nov_log = [r for r in logger.rewards
                   if r["bandit"] == "novelty_threshold"]
        self.assertEqual(nov_log[0]["reward"], nov[0][2])
        self.assertIs(nov_log[0]["decisive"], True)

    def test_decisive_false_forced_admit_applies_zero(self):
        """A forced/bootstrap admit (no existing memory of the type =>
        has_type False) is decisive=False => report_reward applies 0.0
        and LOGS 0.0, not the pre-zeroing split value."""
        logger = _RecordingLogger()
        # No same-type memory in the probe => has_type False. max_sim
        # 0.9 >= threshold 0.5 would REJECT, but bootstrap forces admit.
        provider = FakeAddProvider(
            [{"content": "other", "similarity": 0.9,
              "metadata": {"memory_type": "conversation"}}]
        )
        m = _add_manager(provider, logger)
        _pin_novelty(m, threshold=0.5, arm=2)
        applied = self._spy_update(m)

        resp = m.address_request(_add_syscall("first-of-type", "mem2"))
        self.assertEqual(resp.memory_id, "mem2")  # force-admitted
        decs = m._pending_reward_decisions["mem2"]
        self.assertIs(decs[0].handle[6], True)   # forced
        self.assertIs(decs[0].handle[7], False)  # decisive False

        m.report_reward(["mem2"], 4.0, {"trial_id": TRIAL})
        nov = [a for a in applied if a[0] == "novelty_threshold"]
        self.assertEqual(len(nov), 1)
        self.assertEqual(nov[0][2], 0.0)  # ZEROED
        nov_log = [r for r in logger.rewards
                   if r["bandit"] == "novelty_threshold"]
        self.assertEqual(nov_log[0]["reward"], 0.0)  # logged == applied
        self.assertIs(nov_log[0]["decisive"], False)

    def test_decisive_false_empty_store_admit_applies_zero(self):
        """An empty-store admit (no prior memories at all => max_sim 0.0,
        which is OUTSIDE the [0.1, 0.95) grid) is decisive=False =>
        report_reward applies 0.0. (Distinct decisive=False cause from
        the forced-admit case above.)"""
        logger = _RecordingLogger()
        provider = FakeAddProvider([])  # nothing stored => max_sim 0.0
        m = _add_manager(provider, logger)
        # threshold 0.6 > max_sim 0.0 => admit, NOT forced (has_type is
        # irrelevant since admit is already true); but max_sim 0.0 <
        # grid floor 0.1 => decisive False.
        _pin_novelty(m, threshold=0.6, arm=3)
        applied = self._spy_update(m)

        resp = m.address_request(_add_syscall("only memory", "mem3"))
        self.assertEqual(resp.memory_id, "mem3")  # admitted
        decs = m._pending_reward_decisions["mem3"]
        self.assertIs(decs[0].handle[6], False)  # not forced
        self.assertIs(decs[0].handle[7], False)  # decisive False (max_sim OOB)

        m.report_reward(["mem3"], 4.0, {"trial_id": TRIAL})
        nov = [a for a in applied if a[0] == "novelty_threshold"]
        self.assertEqual(nov[0][2], 0.0)  # ZEROED
        nov_log = [r for r in logger.rewards
                   if r["bandit"] == "novelty_threshold"]
        self.assertEqual(nov_log[0]["reward"], 0.0)

    def test_zeroed_update_still_increments_arm_count(self):
        """P2-C ZEROES the reward but STILL calls policy.update, so the
        arm's update_count increments — the suppression-vs-zeroing
        distinction from P1-A (which skips recording entirely)."""
        provider = FakeAddProvider([])  # empty-store admit => decisive F
        m = _add_manager(provider)
        arm = 3
        _pin_novelty(m, threshold=0.6, arm=arm)
        before = m.gate_policy.policy.arm_update_count("novelty_threshold", arm)
        m.address_request(_add_syscall("m", "mem4"))
        m.report_reward(["mem4"], 4.0, {"trial_id": TRIAL})
        after = m.gate_policy.policy.arm_update_count("novelty_threshold", arm)
        self.assertEqual(
            after, before + 1,
            "zeroed novelty reward must still call update() (arm count "
            "increments), unlike P1-A which skips recording",
        )

    def test_reject_reward_zeroed_inline(self):
        """The inline reject path also honors P2-C: a rejected novelty
        decision (decisive=False by definition) applies 0.0 to the
        bandit. Forced deterministically via reject_reward_sample_rate=1
        so the update always fires."""
        logger = _RecordingLogger()
        # Existing same-type memory (has_type True) so the strict
        # threshold actually REJECTS (no bootstrap force-admit).
        provider = FakeAddProvider(
            [{"content": "prior", "similarity": 0.9,
              "metadata": {"memory_type": TASK}}]
        )
        m = _add_manager(provider, logger)
        # Subtask 6: the reject-reward state lives on the LinUCB gate
        # policy now. Force deterministic behavior: fixed anchor, sample
        # rate 1.0 (every reject updates), fixed RNG.
        import random
        m.gate_policy._novelty_reject_reward = 2.0
        m.gate_policy._reject_reward_sample_rate = 1.0
        m.gate_policy._reject_sample_rng = random.Random(0)
        _pin_novelty(m, threshold=0.5, arm=2)  # max_sim 0.9 >= 0.5 => reject
        applied = self._spy_update(m)

        resp = m.address_request(_add_syscall("dup", "mem5"))
        self.assertIsNone(resp.memory_id)  # rejected, not written
        nov = [a for a in applied if a[0] == "novelty_threshold"]
        # The reject path applied exactly one update, with reward 0.0.
        self.assertEqual(len(nov), 1)
        self.assertEqual(nov[0][2], 0.0)
        rej_log = [r for r in logger.rewards
                   if r["memory_id"] == "__novelty_reject__"]
        self.assertEqual(rej_log[0]["reward"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

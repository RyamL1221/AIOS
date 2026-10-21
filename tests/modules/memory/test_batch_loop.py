"""The learner's batch loop and learner mode (Subtask 16, Step 3).

Config validation, the v3 -> v4 store migration on a real sidecar, the
learner gate policy (settings, per-type thresholds, exploration), the
generic proposer and the framework's limits, the guardrail, the batch
loop's change / accept / rollback / cooldown cycle, and the episode
checker's batch-loop checks.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
import unittest

from aios.memory.gating import build_gate_policy, GatePolicyConfigError
from aios.memory.gating.learner_policy import LearnerPolicy
from aios.memory.gating.types import (
    GATE_NOVELTY, GATE_REDUNDANCY, GATE_SIMILARITY, GateContext,
)
from aios.memory.learner.batch_loop import (
    BatchLoop, BatchLoopConfig, BatchLoopConfigError, GateEstimates,
    GenericProposer, LearnerSettings, OPEN, Proposal, Proposer,
    check_proposal, guardrail, looser_value, parameters,
)
from aios.memory.learner.fast_loop import FastLoopConfig
from aios.memory.learner.store import (
    FL_BIN, FL_MICRO, FastLoopBatch, LearnerStore, SCHEMA_VERSION,
)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                     ".."))
_FIX = os.path.join(_ROOT, "tests", "fixtures")

STATIC = {
    "enabled": False,
    "novelty_threshold": {"default": 0.7, "overrides": [
        {"llm_core": "m", "value": 0.99}]},
    "similarity_threshold": {"default": 0.7, "overrides": [
        {"llm_core": "m", "value": 0.0},
        {"llm_core": "m", "memory_type": "conversation", "value": 0.3}]},
    "redundancy_threshold": {"default": 0.7, "overrides": [
        {"llm_core": "m", "value": 0.889}]},
}


def _cfg(**kw):
    return BatchLoopConfig(enabled=True, **kw)


class ConfigTest(unittest.TestCase):

    def test_defaults_and_validation(self):
        c = BatchLoopConfig.from_config({})
        self.assertFalse(c.enabled)
        self.assertEqual((c.batch_size, c.guard_window, c.ref_window,
                          c.epsilon, c.explore_rate, c.cooldown),
                         (20, 40, 80, 0.25, 0.05, 3))
        self.assertEqual((c.proposer, c.min_traffic, c.min_token_saving),
                         ("cost_aware", 1.0, 20.0))
        # The anchor variant chosen by the anchor study.
        self.assertEqual((c.anchor, c.anchor_update, c.anchor_epsilon),
                         (True, "fixed", 0.35))
        # The removal guard and early stop chosen by their study.
        self.assertEqual((c.removal_guard, c.removal_share,
                          c.removal_min_saving, c.early_stop_trials,
                          c.early_stop_margin),
                         ("cost_benefit", 0.5, 150.0, 10, 1.0))
        c = BatchLoopConfig.from_config({"gate_learner": {"batch_loop": {
            "anchor_epsilon": None}}})
        self.assertIsNone(c.anchor_epsilon)
        c = BatchLoopConfig.from_config({"gate_learner": {"batch_loop": {
            "enabled": True, "batch_size": 10, "reference_window": 40}}})
        self.assertEqual((c.batch_size, c.ref_window), (10, 40))
        for bad in ({"batch_size": 0}, {"epsilon": -1},
                    {"explore_rate": 1.0}, {"guard_level": 1.0},
                    {"max_step": 0}, {"enabled": "yes"}, {"nope": 1},
                    {"proposer": "bandit"}, {"min_token_saving": -1},
                    {"anchor_update": "moving"}, {"anchor_epsilon": -1}):
            with self.assertRaises(BatchLoopConfigError, msg=bad):
                BatchLoopConfig.from_config(
                    {"gate_learner": {"batch_loop": bad}})

    def test_shipped_config_validates(self):
        import yaml
        with open(os.path.join(_ROOT, "aios", "config",
                               "config.yaml.example")) as fh:
            mem = yaml.safe_load(fh)["memory"]
        c = BatchLoopConfig.from_config(mem)
        self.assertFalse(c.enabled)


class MigrationV3toV4Test(unittest.TestCase):

    def test_real_v3_sidecar_upgraded_keeping_fast_loop_state(self):
        src = os.path.join(_FIX, "learner_store_v3_fastloop.sqlite")
        conn = sqlite3.connect(src)
        self.assertEqual(conn.execute(
            "SELECT version FROM schema_version").fetchall(), [(3,)])
        conn.close()
        d = tempfile.mkdtemp(prefix="v3v4_")
        try:
            path = os.path.join(d, "s.sqlite")
            shutil.copy(src, path)
            # The fast-loop state as the v3 code reads it (opened via a
            # copy so the original stays v3).
            ref_path = os.path.join(d, "ref.sqlite")
            shutil.copy(src, ref_path)
            store = LearnerStore(path)
            try:
                self.assertEqual(SCHEMA_VERSION, 4)
                snap = store.fast_loop_snapshot()
                self.assertGreater(len(snap["trials"]), 0)
                self.assertGreater(len(snap["gate_bins"]), 0)
                self.assertEqual(store.bl_history(), [])
                store.bl_apply("m", {"version": 1}, settings={
                    ("similarity", "m", "conversation"): 0.4},
                    versions={1: {"similarity|conversation": 0.4}},
                    history=[{"kind": "change"}])
                self.assertEqual(store.bl_settings(),
                                 {("similarity", "m", "conversation"): 0.4})
                self.assertEqual(store.bl_history()[0]["seq"], 1)
            finally:
                store.close()
            conn = sqlite3.connect(path)
            self.assertEqual(conn.execute(
                "SELECT version FROM schema_version").fetchall(), [(4,)])
            conn.close()
            # Fast-loop rows are untouched by the upgrade.
            ref = LearnerStore(ref_path)
            again = LearnerStore(path)
            try:
                self.assertEqual(
                    json.dumps(ref.fast_loop_snapshot(), sort_keys=True),
                    json.dumps(again.fast_loop_snapshot(), sort_keys=True))
            finally:
                ref.close()
                again.close()
        finally:
            shutil.rmtree(d, ignore_errors=True)


class FactoryTest(unittest.TestCase):

    def _mem(self, fast=True, batch=True):
        return {"gate_policy": {"mode": "learner"},
                "static_thresholds": STATIC,
                "gate_learner": {"fast_loop": {"enabled": fast},
                                 "batch_loop": {"enabled": batch}}}

    def test_learner_mode_needs_both_loops(self):
        for fast, batch in ((False, True), (True, False), (False, False)):
            with self.assertRaises(GatePolicyConfigError):
                build_gate_policy(self._mem(fast, batch))
        policy, mode = build_gate_policy(self._mem())
        self.assertEqual(mode, "learner")
        self.assertIsInstance(policy, LearnerPolicy)

    def test_initial_settings_are_the_static_thresholds(self):
        policy, _ = build_gate_policy(self._mem())
        s = policy.settings
        self.assertEqual(s.value("similarity", "m", "conversation"), 0.3)
        self.assertEqual(s.value("similarity", "m", "profile"), 0.0)
        self.assertEqual(s.value("novelty", "m", "profile"), 0.99)
        self.assertEqual(s.value("redundancy", "m", ""), 0.889)
        self.assertEqual(s.value("novelty", "other", "profile"), 0.7)


class PolicyTest(unittest.TestCase):

    def test_decisions_per_type_and_version(self):
        pol = LearnerPolicy(STATIC, _cfg(explore_rate=0.0))
        d = pol.decide(GateContext(
            gate=GATE_SIMILARITY, llm_core="m",
            candidate_memory_types=["profile", "conversation"]))
        self.assertEqual(d.threshold, 0.0)
        self.assertEqual(d.thresholds_by_type,
                         {"profile": 0.0, "conversation": 0.3})
        self.assertEqual(d.settings_version, 0)
        pol.settings.apply("m", {("novelty", "m", "conversation"): 0.9}, 3)
        n = pol.decide(GateContext(gate=GATE_NOVELTY, llm_core="m",
                                   task_type="conversation",
                                   memory_type="conversation", max_sim=0.5))
        self.assertEqual((n.threshold, n.settings_version), (0.9, 3))
        r = pol.decide(GateContext(gate=GATE_REDUNDANCY, llm_core="m"))
        self.assertEqual(r.threshold, 0.889)

    def test_exploration_is_capped_deterministic_and_per_trial(self):
        events = []
        pol = LearnerPolicy(STATIC, _cfg(explore_rate=0.2))
        pol._emit_explore = lambda **f: events.append(f)
        for i in range(400):
            for gate in (GATE_NOVELTY, GATE_SIMILARITY, GATE_REDUNDANCY):
                pol.decide(GateContext(
                    gate=gate, llm_core="m", trial_id=str(i), run_id="r",
                    memory_type="profile", task_type="profile",
                    candidate_memory_types=["conversation"]))
        explored = {e["trial_id"] for e in events}
        self.assertEqual(len(events), len(explored))     # one per trial
        self.assertLessEqual(len(explored) / 400, 0.2)
        self.assertGreater(len(explored), 40)
        self.assertAlmostEqual(pol.explore_share("m"), len(explored) / 400)
        # Every exploration is one parameter one step looser.
        for e in events:
            self.assertEqual(e["explore_value"], looser_value(
                e["gate"], e["base_value"], 0.1, 0.02))
        # Same seed -> same trials and parameters.
        again = []
        pol2 = LearnerPolicy(STATIC, _cfg(explore_rate=0.2))
        pol2._emit_explore = lambda **f: again.append(f)
        for i in range(400):
            pol2.decide(GateContext(gate=GATE_REDUNDANCY, llm_core="m",
                                    trial_id=str(i), run_id="r"))
        self.assertEqual(events, again)
        # No trial id: never explores.
        self.assertIsNone(pol.explore_for("r", None, "m"))

    def test_explored_parameter_is_used_by_that_trial_only(self):
        pol = LearnerPolicy(STATIC, _cfg(explore_rate=0.99))
        # The cap holds on the first trial (1 > 0.99 x 1); the second
        # trial may explore.
        self.assertIsNone(pol.explore_for("r", "0", "m"))
        info = pol.explore_for("r", "1", "m")
        self.assertIsNotNone(info)
        gate, mt = info["gate"], info["memory_type"]
        ctx = dict(llm_core="m", run_id="r", trial_id="1")
        if gate == "similarity":
            d = pol.decide(GateContext(gate=GATE_SIMILARITY,
                                       candidate_memory_types=[mt], **ctx))
            self.assertEqual((d.thresholds_by_type or {}).get(
                mt, d.threshold), info["explore_value"])
        elif gate == "novelty":
            d = pol.decide(GateContext(gate=GATE_NOVELTY, memory_type=mt,
                                       task_type=mt, **ctx))
            self.assertEqual(d.threshold, info["explore_value"])
        self.assertEqual(pol.settings.value(gate, "m", mt),
                         info["base_value"])


def _bins(store, core, gate, mt, rows, clock=1):
    """Write gate-bin counters: rows = {bin: {counter: n}}."""
    store.bl_state  # noqa: B018 - store is v4
    batch = FastLoopBatch(run_id="r", trial_id=f"t{clock}", gamma=1.0,
                          on_time=True)
    batch.new_trial = {"user_id": "u", "llm_core": core,
                       "user_clock": clock, "core_clock": clock,
                       "missing_expected": 0, "reward": 4.0}
    batch.clock_updates = {("user", "u"): clock, ("core", core): clock}
    for b, counters in rows.items():
        for name, n in counters.items():
            batch.contributions.append(
                (FL_BIN, (gate, core, mt, b), name, clock, n))
    store.apply_fast_loop_batch(batch)


class ProposerTest(unittest.TestCase):

    def setUp(self):
        self.store = LearnerStore(":memory:")
        self.fl = FastLoopConfig(enabled=True)

    def _est(self, cfg):
        return GateEstimates(self.store, "m", self.fl, cfg)

    def test_tighten_to_the_strictest_unused_range(self):
        # Conversation candidates: bins 15-19 ([0.30, 0.40)) never used,
        # bins 20+ often used.
        rows = {b: {"kept_used": 0, "kept_unused": 30} for b in range(15, 20)}
        rows.update({b: {"kept_used": 20, "kept_unused": 10}
                     for b in range(20, 26)})
        _bins(self.store, "m", "retrieval", "conversation", rows)
        cfg = _cfg(discounted=False)
        prop = GenericProposer(cfg, 0.02)
        cur = {("similarity", "m", "conversation"): 0.3}
        out = prop.propose(self._est(cfg), cur, [])
        self.assertEqual(len(out), 1)
        p = out[0]
        self.assertEqual((p.direction, p.new_value), ("tighten", 0.4))
        self.assertLessEqual(p.evidence["hi"], cfg.max_drop_usage)
        self.assertIsNone(check_proposal(p, cfg))
        # With little evidence nothing is proposed.
        cfg2 = _cfg(discounted=False, min_evidence=1000)
        self.assertEqual(GenericProposer(cfg2, 0.02).propose(
            self._est(cfg2), cur, []), [])

    def test_loosen_when_dropped_bins_are_missed(self):
        rows = {b: {"dropped": 10,
                    "dropped_then_missed_w": 5 * FL_MICRO}
                for b in range(10, 15)}
        _bins(self.store, "m", "retrieval", "profile", rows)
        cfg = _cfg(discounted=False)
        cur = {("similarity", "m", "profile"): 0.3}
        p = GenericProposer(cfg, 0.02).propose(self._est(cfg), cur, [])[0]
        self.assertEqual((p.direction, p.new_value), ("loosen", 0.2))
        self.assertGreater(p.evidence["lo"], cfg.max_drop_miss)
        # Novelty: rejects in [0.9, 1.0) later missed -> loosen.
        _bins(self.store, "m", "novelty", "conversation",
              {b: {"rejected": 10, "rejected_then_missed_w": 4 * FL_MICRO}
               for b in range(45, 50)}, clock=2)
        cur = {("novelty", "m", "conversation"): 0.9}
        p = GenericProposer(cfg, 0.02).propose(self._est(cfg), cur, [])[0]
        self.assertEqual((p.direction, p.new_value), ("loosen", 1.0))

    def test_empty_range_is_a_free_tighten(self):
        rows = {b: {"kept_used": 10, "kept_unused": 10}
                for b in range(20, 30)}
        _bins(self.store, "m", "retrieval", "profile", rows)
        cfg = _cfg(discounted=False)
        cur = {("similarity", "m", "profile"): 0.0}
        p = GenericProposer(cfg, 0.02).propose(self._est(cfg), cur, [])[0]
        self.assertEqual((p.direction, p.new_value), ("tighten", 0.1))
        self.assertTrue(p.evidence["empty"])

    def test_framework_refusals(self):
        cfg = _cfg()
        par = ("similarity", "m", "profile")
        ok = Proposal(par, 0.2, 0.3, "tighten",
                      {"kind": "usage", "n": 100, "hi": 0.05, "lo": 0.0})
        self.assertIsNone(check_proposal(ok, cfg))
        cases = {
            "more than one step": Proposal(par, 0.2, 0.5, "tighten",
                                           ok.evidence),
            "direction": Proposal(par, 0.2, 0.1, "tighten", ok.evidence),
            "evidence n": Proposal(par, 0.2, 0.3, "tighten",
                                   dict(ok.evidence, n=3)),
            "upper bound": Proposal(par, 0.2, 0.3, "tighten",
                                    dict(ok.evidence, hi=0.5)),
            "lower bound": Proposal(par, 0.2, 0.1, "loosen",
                                    {"kind": "miss", "n": 100, "lo": 0.01}),
        }
        for want, p in cases.items():
            self.assertIn(want, check_proposal(p, cfg) or "", want)
        # Novelty may step from 0.92 to OPEN (1.01).
        self.assertIsNone(check_proposal(Proposal(
            ("novelty", "m", "profile"), 0.92, OPEN, "loosen",
            {"kind": "miss", "n": 100, "lo": 0.3}), cfg))


class GuardrailTest(unittest.TestCase):

    def test_accept_and_reject(self):
        cfg = _cfg(bootstrap_samples=4000)
        same = guardrail([4.0, 4.5] * 30, [4.0, 4.5] * 30, cfg, seed=1)
        self.assertTrue(same["accept"])
        worse = guardrail([4.5] * 40 + [5.0] * 20, [3.5] * 40 + [4.0] * 20,
                          cfg, seed=1)
        self.assertFalse(worse["accept"])
        self.assertLess(worse["lower_bound"], -cfg.epsilon)
        self.assertEqual(guardrail([4.0, 4.5] * 30, [4.0, 4.5] * 30, cfg,
                                   seed=1), same)       # deterministic


class _Fixed(Proposer):
    """Proposes one fixed move whenever asked."""

    name = "fixed"

    def __init__(self, param, new, direction="tighten"):
        self.param, self.new, self.direction = param, new, direction

    def propose(self, est, cur, hist):
        if abs(cur[self.param] - self.new) < 1e-9:
            return []
        ev = ({"kind": "usage", "n": 1000, "p": 0.0, "lo": 0.0, "hi": 0.0}
              if self.direction == "tighten" else
              {"kind": "miss", "n": 1000, "p": 1.0, "lo": 1.0, "hi": 1.0})
        return [Proposal(self.param, cur[self.param], self.new,
                         self.direction, ev, self.name)]


class BatchCycleTest(unittest.TestCase):
    """The change / guardrail / rollback / cooldown cycle on scripted
    rewards (one llm_core; the hook is driven directly)."""

    def setUp(self):
        self.store = LearnerStore(":memory:")
        self.fl = FastLoopConfig(enabled=True)
        self.settings = LearnerSettings(STATIC)
        self.events = []
        self.param = ("similarity", "m", "conversation")

    def _loop(self, proposer, **kw):
        # Scripted rewards, no fast-loop statistics: no traffic gate.
        # The early stop is off unless a test turns it on (its check at
        # 10 trials would coincide with these 10-trial windows).
        kw.setdefault("early_stop_trials", 0)
        cfg = _cfg(batch_size=10, guard_window=10, reference_window=10,
                   cooldown=2, min_traffic=0.0, **kw)
        return BatchLoop(self.store, cfg, self.fl, self.settings,
                         proposer=proposer,
                         emit=lambda **f: self.events.append(f))

    def _trials(self, loop, rewards, start, explore=()):
        for i, r in enumerate(rewards):
            clock = start + i
            tid = str(clock)
            batch = FastLoopBatch(run_id="r", trial_id=tid, gamma=1.0,
                                  on_time=True)
            batch.new_trial = {"user_id": "u", "llm_core": "m",
                               "user_clock": clock, "core_clock": clock,
                               "missing_expected": 0, "reward": r}
            batch.clock_updates = {("user", "u"): clock,
                                   ("core", "m"): clock}
            self.store.apply_fast_loop_batch(batch)
            evs = [{"event": "retrieval", "run_id": "r", "trial_id": tid,
                    "settings_version": self.settings.version("m")}]
            if clock in explore:
                evs.append({"event": "explore", "run_id": "r",
                            "trial_id": tid, "gate": "novelty",
                            "memory_type": "profile", "base_value": 0.99,
                            "explore_value": OPEN})
            loop.on_trial_applied(("r", tid), evs)

    def test_harmful_change_is_rolled_back_exactly_then_held(self):
        loop = self._loop(_Fixed(self.param, 0.4))
        before = self.settings.as_keys("m")
        self._trials(loop, [4.5] * 10, 1)              # batch 1: propose
        self.assertEqual(self.events[-1]["status"], "proposed")
        self.assertEqual(self.settings.value(*self.param), 0.4)
        self._trials(loop, [3.0] * 10, 11)             # batch 2: guard
        self.assertEqual(self.events[-1]["status"], "rolled_back")
        self.assertFalse(self.events[-1]["guardrail"]["accept"])
        self.assertEqual(self.settings.as_keys("m"), before)
        st = self.store.bl_state("m")
        self.assertEqual(self.store.bl_version_settings("m", st["version"]),
                         before)
        self.assertEqual(self.store.bl_settings(), {})  # back to initial
        # Held for `cooldown` batches: refused with the reason.
        self._trials(loop, [4.5] * 10, 21)
        refused = self.events[-1]["proposals"][0]
        self.assertEqual(refused["reason"], "parameter on cooldown")
        self.assertIsNone(self.events[-1]["applied"])

    def test_harmless_change_is_accepted_and_one_at_a_time(self):
        loop = self._loop(_Fixed(self.param, 0.4))
        self._trials(loop, [4.0, 4.5] * 5, 1)
        pending = self.events[-1]["pending"]
        self.assertIsNotNone(pending)
        # While pending, no new change: the next batch waits or decides.
        self._trials(loop, [4.0, 4.5] * 5, 11)
        ev = self.events[-1]
        self.assertEqual(ev["guardrail"]["proposal_id"], pending)
        self.assertTrue(ev["guardrail"]["accept"])
        kinds = [h["kind"] for h in self.store.bl_history("m")]
        self.assertEqual(kinds, ["init", "change", "accept"])

    def test_exploration_trials_are_out_of_the_windows(self):
        loop = self._loop(_Fixed(self.param, 0.4))
        self._trials(loop, [4.5] * 10, 1)
        # Post-change window: explored trials score 1.0 and must not
        # count; 10 more clean trials do.
        explore = set(range(11, 16))
        self._trials(loop, [1.0] * 5 + [4.5] * 15, 11, explore=explore)
        g = next(e["guardrail"] for e in self.events if e["guardrail"])
        self.assertEqual(g["n_post"], 10)
        self.assertEqual(g["mean_post"], 4.5)
        self.assertTrue(g["accept"])
        rows = self.store.bl_trials("m")
        self.assertEqual({r["core_clock"] for r in rows if r["explore"]},
                         explore)


class EpisodeChecksTest(unittest.TestCase):

    def test_batch_event_checks(self):
        from scripts.check_episodes import (
            _check_batch_events, check_explore_share,
        )
        settings = {k: 0.5 for k in (
            "similarity|profile", "similarity|task_context",
            "similarity|conversation", "novelty|profile",
            "novelty|task_context", "novelty|conversation", "redundancy|")}
        good = {"event": "batch", "llm_core": "m", "batch_index": 1,
                "status": "proposed", "settings": dict(
                    settings, **{"similarity|conversation": 0.6}),
                "proposals": [{"id": "p1", "parameter": {
                    "gate": "similarity", "llm_core": "m",
                    "memory_type": "conversation"}, "old_value": 0.5,
                    "new_value": 0.6, "direction": "tighten",
                    "evidence": {}, "accepted_by_framework": True,
                    "selected": True}],
                "applied": "p1", "guardrail": {"accept": False,
                                               "lower_bound": -0.3,
                                               "epsilon": 0.15}}
        self.assertTrue(_check_batch_events([good], "learner")[0])
        bad = json.loads(json.dumps(good))
        bad["guardrail"]["accept"] = True
        self.assertFalse(_check_batch_events([bad], "learner")[0])
        bad = json.loads(json.dumps(good))
        bad["applied"] = None
        self.assertFalse(_check_batch_events([bad], "learner")[0])
        self.assertFalse(_check_batch_events([good], "static")[0])
        # The anchor check uses its own margin (anchor_epsilon 0.35).
        anc = json.loads(json.dumps(good))
        anc["guardrail"].update(accept=True, lower_bound=-0.1,
                                epsilon=0.25, anchor={
                                    "accept": True, "lower_bound": -0.3,
                                    "epsilon": 0.35})
        self.assertTrue(_check_batch_events([anc], "learner")[0])
        trials = [{"event": "reward", "llm_core": "m", "run_id": "r",
                   "trial_id": str(i)} for i in range(20)]
        one = [{"event": "explore", "llm_core": "m", "run_id": "r",
                "trial_id": "3"}]
        self.assertTrue(check_explore_share(trials + one, "learner",
                                            0.05)[0])
        self.assertFalse(check_explore_share(trials + one * 2, "learner",
                                             0.05)[0])
        two = one + [dict(one[0], trial_id="4")]
        self.assertFalse(check_explore_share(trials + two, "learner",
                                             0.05)[0])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Subtask 16 follow-up: cost-aware proposer, free-move batching, traffic
# ---------------------------------------------------------------------------
from aios.memory.learner.batch_loop import CostAwareProposer  # noqa: E402


class CostAwareProposerTest(unittest.TestCase):

    def setUp(self):
        self.store = LearnerStore(":memory:")
        self.fl = FastLoopConfig(enabled=True)

    def _est(self, cfg, tokens=490.0, trials=10.0):
        est = GateEstimates(self.store, "m", self.fl, cfg)
        est.tokens_per_injection = {"conversation": tokens}
        est.trials_raw = est.trials_discounted = trials
        return est

    def test_tightens_used_memories_when_it_saves_tokens(self):
        # Conversation memories in [0.5, 0.6) are injected and USED 40%
        # of the time: the generic rule would never drop them.
        rows = {b: {"kept_used": 8, "kept_unused": 12}
                for b in range(25, 35)}
        _bins(self.store, "m", "retrieval", "conversation", rows)
        cfg = _cfg(discounted=False)
        cur = {("similarity", "m", "conversation"): 0.5}
        self.assertEqual(GenericProposer(cfg, 0.02).propose(
            self._est(cfg), cur, []), [])
        p = CostAwareProposer(cfg, 0.02).propose(self._est(cfg), cur, [])
        tight = [x for x in p if x.direction == "tighten"]
        self.assertEqual(len(tight), 1)
        ev = tight[0].evidence
        self.assertEqual(ev["kind"], "cost")
        self.assertEqual(tight[0].new_value, 0.6)
        # 5 bins x 20 injected / 10 trials x 490 tokens.
        self.assertAlmostEqual(ev["est_tokens_per_trial"], -4900.0)
        self.assertIsNone(check_proposal(tight[0], cfg))
        # Too small a saving is not proposed.
        cfg2 = _cfg(discounted=False, min_token_saving=1e5)
        self.assertEqual([x for x in CostAwareProposer(cfg2, 0.02).propose(
            self._est(cfg2), cur, []) if x.direction == "tighten"], [])

    def test_free_move_stops_one_step_below_the_data(self):
        rows = {b: {"kept_used": 3, "kept_unused": 3} for b in range(25, 35)}
        _bins(self.store, "m", "retrieval", "conversation", rows)
        cfg = _cfg(discounted=False)
        cur = {("similarity", "m", "conversation"): 0.0}
        p = CostAwareProposer(cfg, 0.02).propose(self._est(cfg), cur, [])
        free = [x for x in p if (x.evidence or {}).get("empty")]
        self.assertEqual(len(free), 1)
        self.assertAlmostEqual(free[0].new_value, 0.4)   # data from 0.5
        self.assertIsNone(check_proposal(free[0], cfg))  # multi-step ok

    def test_no_free_moves_on_novelty(self):
        _bins(self.store, "m", "novelty", "profile",
              {0: {"admitted": 30}})
        cfg = _cfg(discounted=False)
        cur = {("novelty", "m", "profile"): 1.01}
        self.assertEqual(CostAwareProposer(cfg, 0.02).propose(
            self._est(cfg), cur, []), [])


class _Scripted(Proposer):
    name = "scripted"

    def __init__(self, props):
        self.props = props

    def propose(self, est, cur, hist):
        return [Proposal(p, cur[p], new, d, dict(ev), self.name)
                for p, new, d, ev in self.props
                if abs(cur[p] - new) > 1e-9]


FREE = {"kind": "usage", "n": 100, "p": 0.0, "lo": 0.0, "hi": 0.0,
        "empty": True}
COST = {"kind": "cost", "n": 100, "est_tokens_per_trial": -300.0,
        "score": 300.0}
MISS = {"kind": "miss", "n": 100, "p": 0.5, "lo": 0.4, "hi": 0.6}


class FrameworkFollowUpTest(BatchCycleTest):
    """Free moves all at once, traffic, direction cooldown + backoff,
    loosening that must show a gain."""

    def _loop(self, proposer, **kw):
        cfg = _cfg(batch_size=10, guard_window=10, reference_window=10,
                   cooldown=2, **dict(dict(min_traffic=0.0,
                                           early_stop_trials=0), **kw))
        return BatchLoop(self.store, cfg, self.fl, self.settings,
                         proposer=proposer,
                         emit=lambda **f: self.events.append(f))

    def test_all_free_moves_in_one_batch_plus_a_real_change(self):
        props = [(("similarity", "m", "profile"), 0.3, "tighten", FREE),
                 (("similarity", "m", "task_context"), 0.3, "tighten", FREE),
                 (self.param, 0.4, "tighten", COST)]
        loop = self._loop(_Scripted(props))
        self._trials(loop, [4.5] * 10, 1)
        ev = self.events[-1]
        self.assertEqual(len(ev["accepted_without_guardrail"]), 2)
        self.assertEqual(ev["applied"], f"m#1#{'similarity|conversation'}")
        self.assertEqual(ev["settings"]["similarity|profile"], 0.3)
        self.assertEqual(ev["settings"]["similarity|task_context"], 0.3)
        self.assertEqual(ev["settings"]["similarity|conversation"], 0.4)
        self.assertIsNotNone(ev["pending"])
        # The free moves stay in the reference: the guardrail decides
        # with a 10-trial reference although the settings changed.
        self._trials(loop, [4.5] * 10, 11)
        g = self.events[-1]["guardrail"]
        self.assertTrue(g["accept"])
        self.assertEqual(g["est_token_change"], -300.0)
        self.assertIn("realized_token_change", g)

    def test_no_traffic_is_refused(self):
        loop = self._loop(_Scripted([(self.param, 0.4, "tighten", COST)]),
                          min_traffic=1.0)
        self._trials(loop, [4.5] * 10, 1)
        self.assertEqual(self.events[-1]["proposals"][0]["reason"],
                         "no traffic in the evidence window")

    def test_loosening_must_show_a_gain_and_backs_off(self):
        self.settings.apply("m", {self.param: 0.5}, 0)
        loop = self._loop(_Scripted([
            (self.param, 0.4, "loosen", MISS),
            (self.param, 0.6, "tighten", COST)]))
        self._trials(loop, [4.0, 4.5] * 5, 1)          # loosen proposed
        self.assertEqual(self.events[-1]["proposals"][0]["direction"],
                         "loosen")
        self._trials(loop, [4.0, 4.5] * 5, 11)         # equal quality
        g = self.events[-1]["guardrail"]
        self.assertTrue(g["require_gain"])
        self.assertFalse(g["accept"])                  # no gain: rollback
        st = self.store.bl_state("m")
        key = "similarity|conversation|loosen"
        self.assertEqual(st["rollbacks"][key], 1)
        self.assertEqual(st["cooldowns"][key], 2 + 2)
        # Same batch: the tightening of that parameter is NOT held.
        self.assertEqual(self.events[-1]["applied"],
                         "m#2#similarity|conversation")
        self.assertEqual(self.events[-1]["settings"][
            "similarity|conversation"], 0.6)


class StepRoundingTest(unittest.TestCase):
    """A cost-aware move off the grid (a tuned threshold such as 0.99)
    rounds toward the threshold, so it is never more than one step (the
    live smoke run proposed 0.99 -> 0.88 and the framework refused it)."""

    def test_novelty_from_an_off_grid_threshold(self):
        store = LearnerStore(":memory:")
        fl = FastLoopConfig(enabled=True)
        # One memory: removing it is a full removal, which the removal
        # guard refuses; this test is about the step only.
        cfg = _cfg(discounted=False, min_token_saving=0.0, min_evidence=1,
                   removal_guard="off")
        est = GateEstimates(store, "m", fl, cfg)
        est.admits = [{"fl_admit_bin": 45, "fl_admit_memory_type":
                       "conversation", "fl_injected_tokens": 500,
                       "fl_used": 1, "fl_unused": 1}]
        est.trials_raw = 10.0
        p = CostAwareProposer(cfg, 0.02).propose(
            est, {("novelty", "m", "conversation"): 0.99}, [])
        tight = [x for x in p if x.direction == "tighten"]
        self.assertEqual(len(tight), 1)
        self.assertAlmostEqual(tight[0].new_value, 0.9)
        self.assertIsNone(check_proposal(tight[0], cfg))


class AnchorTest(BatchCycleTest):
    """Cumulative anchor (Subtask 16 follow-up): each change must also
    be non-inferior to a fixed window of the best accepted settings so
    far, so small accepted losses cannot ratchet quality down."""

    def _loop(self, proposer, **kw):
        # The anchor margin = epsilon unless a test sets its own.
        kw.setdefault("anchor_epsilon", None)
        kw.setdefault("early_stop_trials", 0)
        cfg = _cfg(batch_size=10, guard_window=10, reference_window=10,
                   cooldown=2, min_traffic=0.0, **kw)
        return BatchLoop(self.store, cfg, self.fl, self.settings,
                         proposer=proposer,
                         emit=lambda **f: self.events.append(f))

    @staticmethod
    def _r(mean):
        return [mean - 0.02, mean + 0.02] * 5

    def _two_steps(self, **kw):
        props = [(self.param, 0.4, "tighten", COST),
                 (self.param, 0.5, "tighten", COST)]

        class Next(Proposer):
            name = "next"

            def propose(self, est, cur, hist):
                v = cur[props[0][0]]
                for p, new, d, ev in props:
                    if new > v + 1e-9:
                        return [Proposal(p, v, new, d, dict(ev), "next")]
                return []

        loop = self._loop(Next(), **kw)
        self._trials(loop, self._r(4.5), 1)      # change 1 (-> 0.4)
        self._trials(loop, self._r(4.35), 11)    # -0.15: accepted; change 2
        self._trials(loop, self._r(4.2), 21)     # -0.15 vs ref, -0.30 vs anchor
        return [e["guardrail"] for e in self.events if e["guardrail"]]

    def test_a_ratchet_step_is_rolled_back_by_the_anchor(self):
        g1, g2 = self._two_steps()
        self.assertTrue(g1["accept"])
        self.assertTrue(g1["anchor"]["accept"])
        self.assertTrue(g2["reference_accept"])          # -0.15 vs ref
        self.assertFalse(g2["anchor"]["accept"])         # -0.30 vs anchor
        self.assertFalse(g2["accept"])
        self.assertAlmostEqual(g2["anchor"]["mean_reference"], 4.5)
        self.assertEqual(self.settings.value(*self.param), 0.4)
        # Without the anchor the same step is accepted (the ratchet).
        self.setUp()
        g1, g2 = self._two_steps(anchor=False)
        self.assertTrue(g2["accept"])
        self.assertNotIn("anchor", g2)
        self.assertEqual(self.settings.value(*self.param), 0.5)

    def test_a_better_change_becomes_the_anchor(self):
        loop = self._loop(_Fixed(self.param, 0.4), anchor_update="best_mean")
        self._trials(loop, self._r(4.2), 1)
        self._trials(loop, self._r(4.6), 11)    # better: new anchor
        st = self.store.bl_state("m")
        self.assertAlmostEqual(st["anchor"]["mean"], 4.6)
        self.assertEqual(st["anchor"]["proposal_id"],
                         "m#1#similarity|conversation")
        self.assertEqual(len(st["anchor"]["trials"]), 10)


class AnchorUpdateRuleTest(AnchorTest):
    """``anchor_update: significant`` moves the anchor only when the new
    window is significantly better (one-sided 90% lower bound of
    post - anchor > 0); ``best_mean`` moves it on any higher mean, so
    noise biases the anchor upward."""

    def _run(self, post_mean, rule):
        self.setUp()
        loop = self._loop(_Fixed(self.param, 0.4), anchor_update=rule)
        noisy = [4.0, 4.4, 4.2, 4.6, 4.3, 4.1, 4.5, 4.2, 4.4, 4.3]
        self._trials(loop, noisy, 1)                     # anchor ~4.3
        shift = post_mean - sum(noisy) / len(noisy)
        self._trials(loop, [r + shift for r in noisy], 11)
        g = next(e["guardrail"] for e in self.events if e["guardrail"])
        return g, self.store.bl_state("m")["anchor"]

    def test_slightly_better_does_not_move_a_significant_anchor(self):
        g, anchor = self._run(4.35, "significant")
        self.assertTrue(g["accept"])
        self.assertLessEqual(g["anchor"]["lower_bound"], 0)
        self.assertIsNone(anchor["proposal_id"])          # unchanged
        self.assertAlmostEqual(anchor["mean"], 4.3)

    def test_clearly_better_moves_a_significant_anchor(self):
        g, anchor = self._run(4.9, "significant")
        self.assertGreater(g["anchor"]["lower_bound"], 0)
        self.assertEqual(anchor["proposal_id"],
                         "m#1#similarity|conversation")
        self.assertAlmostEqual(anchor["mean"], 4.9)

    def test_best_mean_moves_on_noise(self):
        # The same slightly better window moves a best_mean anchor (the
        # upward bias the significant rule removes).
        g, anchor = self._run(4.35, "best_mean")
        self.assertLessEqual(g["anchor"]["lower_bound"], 0)
        self.assertEqual(anchor["proposal_id"],
                         "m#1#similarity|conversation")


class FixedAnchorTest(AnchorTest):
    """``anchor_update: fixed``: the anchor is every non-exploration
    trial under the starting settings (up to ANCHOR_MAX_TRIALS),
    collected until the first guarded change is applied; it never
    moves, and ``anchor_epsilon`` is its own margin."""

    def _better_then_slightly_worse(self, rule):
        self.setUp()
        props = [(self.param, 0.4), (self.param, 0.5)]

        class Next(Proposer):
            name = "next"

            def propose(self, est, cur, hist):
                v = cur[props[0][0]]
                for p, new in props:
                    if new > v + 1e-9:
                        return [Proposal(p, v, new, "tighten", dict(COST),
                                         "next")]
                return []

        loop = self._loop(Next(), anchor_update=rule)
        self._trials(loop, self._r(4.3), 1)      # start: change 1
        self._trials(loop, self._r(4.9), 11)     # better: accepted
        self._trials(loop, self._r(4.7), 21)     # -0.2 vs the better one
        return [e["guardrail"] for e in self.events if e["guardrail"]]

    def test_an_accepted_better_change_does_not_move_the_anchor(self):
        g1, g2 = self._better_then_slightly_worse("fixed")
        self.assertTrue(g1["accept"])
        self.assertGreater(g1["anchor"]["lower_bound"], 0)  # clearly better
        # The second decision still compares with the starting window.
        self.assertAlmostEqual(g2["anchor"]["mean_reference"], 4.3)
        self.assertEqual(g2["anchor"]["n_reference"], 10)
        self.assertIsNone(g2["anchor"]["anchor_proposal_id"])
        self.assertTrue(g2["accept"])
        # A moving anchor (best_mean) would have moved to the better one.
        g1, g2 = self._better_then_slightly_worse("best_mean")
        self.assertAlmostEqual(g2["anchor"]["mean_reference"], 4.9)

    def _delayed(self, delay_batches, **kw):
        param = self.param

        class Later(Proposer):
            name = "later"
            calls = 0

            def propose(self, est, cur, hist):
                Later.calls += 1
                if Later.calls <= delay_batches or abs(
                        cur[param] - 0.4) < 1e-9:
                    return []
                return [Proposal(param, cur[param], 0.4, "tighten",
                                 dict(COST), "later")]

        return self._loop(Later(), anchor_update="fixed", **kw)

    def test_the_window_grows_until_the_first_change(self):
        loop = self._delayed(2)
        self._trials(loop, self._r(4.3) * 3, 1)    # change at clock 30
        self._trials(loop, self._r(4.3), 31)
        g = next(e["guardrail"] for e in self.events if e["guardrail"])
        self.assertEqual(g["n_reference"], 10)            # reference window
        self.assertEqual(g["anchor"]["n_reference"], 30)  # every start trial
        self.assertEqual(self.store.bl_state("m")["anchor_closed_clock"],
                         30)

    def test_the_window_is_capped(self):
        from aios.memory.learner.batch_loop import ANCHOR_MAX_TRIALS
        loop = self._delayed(20)
        self._trials(loop, self._r(4.3) * 21, 1)
        self._trials(loop, self._r(4.3), 211)
        g = next(e["guardrail"] for e in self.events if e["guardrail"])
        self.assertEqual(g["anchor"]["n_reference"], ANCHOR_MAX_TRIALS)

    def test_anchor_epsilon_is_its_own_margin(self):
        g1, g2 = self._two_steps(anchor_update="fixed")
        self.assertTrue(g2["reference_accept"])
        self.assertFalse(g2["anchor"]["accept"])          # -0.30 > 0.25
        self.setUp()
        g1, g2 = self._two_steps(anchor_update="fixed", anchor_epsilon=0.35)
        self.assertEqual(g2["anchor"]["epsilon"], 0.35)
        self.assertEqual(g2["epsilon"], 0.25)
        self.assertTrue(g2["anchor"]["accept"])
        self.assertTrue(g2["accept"])


# ---------------------------------------------------------------------------
# Subtask 16 follow-up 2: removal guard and early stop (known issue 34)
# ---------------------------------------------------------------------------
def _cost(saving, share, usage_hi):
    return {"kind": "cost", "n": 100, "est_tokens_per_trial": -saving,
            "score": saving, "removal_share": share,
            "type_usage_hi": usage_hi}


class RemovalGuardTest(unittest.TestCase):
    """A tightening that removes most of a type's injected items needs a
    large saving (cost_benefit) or a low usage bound."""

    P = ("similarity", "m", "profile")

    def _check(self, guard, ev):
        from aios.memory.learner.batch_loop import check_proposal
        return check_proposal(Proposal(self.P, 0.34, 0.44, "tighten", ev,
                                       "cost_aware"),
                              _cfg(removal_guard=guard))

    def test_the_pilot_profile_move_is_refused(self):
        ev = _cost(36.0, 0.98, 1.0)                # s16pilot2 clock 600
        self.assertIsNone(self._check("off", ev))
        self.assertIn("removes 98%", self._check("cost_benefit", ev))
        self.assertIsNotNone(self._check("usage_only", ev))

    def test_a_large_saving_passes_cost_benefit_only(self):
        ev = _cost(1000.0, 0.9, 0.6)               # conversation moves
        self.assertIsNone(self._check("cost_benefit", ev))
        self.assertIsNotNone(self._check("usage_only", ev))

    def test_low_usage_or_small_share_passes(self):
        self.assertIsNone(self._check("cost_benefit", _cost(36, 0.9, 0.05)))
        self.assertIsNone(self._check("usage_only", _cost(36, 0.9, 0.05)))
        self.assertIsNone(self._check("cost_benefit", _cost(36, 0.4, 1.0)))
        self.assertIsNone(self._check("cost_benefit", _cost(36, None, 1.0)))

    def test_config(self):
        c = BatchLoopConfig.from_config({"gate_learner": {"batch_loop": {
            "removal_guard": "usage_only", "removal_share": 0.6,
            "removal_min_saving": 200, "early_stop_trials": 10,
            "early_stop_margin": 0.8}}})
        self.assertEqual((c.removal_guard, c.removal_share,
                          c.removal_min_saving, c.early_stop_trials,
                          c.early_stop_margin),
                         ("usage_only", 0.6, 200.0, 10, 0.8))
        for bad in ({"removal_guard": "strict"}, {"removal_share": 1.5},
                    {"removal_min_saving": -1}, {"early_stop_trials": -1},
                    {"early_stop_margin": -0.1}):
            with self.assertRaises(BatchLoopConfigError, msg=bad):
                BatchLoopConfig.from_config(
                    {"gate_learner": {"batch_loop": bad}})


class EarlyStopTest(BatchCycleTest):
    """After ``early_stop_trials`` trials a severely harmful change is
    rolled back at once; a mild one runs to its normal decision."""

    def test_severe_harm_is_rolled_back_early(self):
        loop = self._loop(_Fixed(self.param, 0.4), early_stop_trials=5,
                          early_stop_margin=1.0)
        before = self.settings.as_keys("m")
        self._trials(loop, [4.5, 4.6] * 5, 1)          # propose at 10
        self._trials(loop, [3.0] * 5, 11)              # severe, 5 trials
        ev = self.events[-1]
        self.assertEqual(ev["status"], "rolled_back_early")
        self.assertEqual(ev["core_clock"], 15)
        self.assertTrue(ev["guardrail"]["early"])
        self.assertFalse(ev["guardrail"]["accept"])
        self.assertEqual(ev["guardrail"]["n_post"], 5)
        self.assertEqual(ev["guardrail"]["epsilon"], 1.0)
        self.assertEqual(self.settings.as_keys("m"), before)
        kinds = [h["kind"] for h in self.store.bl_history("m")]
        self.assertEqual(kinds, ["init", "change", "rollback"])
        # Held like a normal rollback.
        self.assertEqual(self.store.bl_state("m")["cooldowns"],
                         {"similarity|conversation|tighten": 4})

    def test_mild_harm_runs_to_the_normal_decision(self):
        loop = self._loop(_Fixed(self.param, 0.4), early_stop_trials=5,
                          early_stop_margin=1.0)
        self._trials(loop, [4.5, 4.6] * 5, 1)
        self._trials(loop, [4.0, 4.1] * 5, 11)         # -0.5: not severe
        statuses = [e["status"] for e in self.events]
        self.assertNotIn("rolled_back_early", statuses)
        self.assertEqual(statuses[-1], "rolled_back")  # normal, at 20
        self.assertEqual(self.events[-1]["guardrail"]["n_post"], 10)
        self.assertTrue(self.store.bl_state("m")["pending"] is None)

    def test_checked_once_and_off_by_default(self):
        loop = self._loop(_Fixed(self.param, 0.4), early_stop_trials=5)
        self._trials(loop, [4.5, 4.6] * 5, 1)
        self._trials(loop, [4.4, 4.6] * 3, 11)
        self.assertTrue(self.store.bl_state("m")["pending"]["early_checked"])
        n = len(self.events)
        self._trials(loop, [3.0] * 3, 17)    # bad later: not re-checked
        self.assertEqual(len(self.events), n)
        self.setUp()
        loop = self._loop(_Fixed(self.param, 0.4), early_stop_trials=0)
        self._trials(loop, [4.5, 4.6] * 5, 1)
        self._trials(loop, [3.0] * 9, 11)
        self.assertNotIn("rolled_back_early",
                         [e["status"] for e in self.events])

    def test_checker_accepts_an_early_rollback(self):
        from scripts.check_episodes import _check_batch_events
        loop = self._loop(_Fixed(self.param, 0.4), early_stop_trials=5)
        self._trials(loop, [4.5, 4.6] * 5, 1)
        self._trials(loop, [3.0] * 5, 11)
        evs = [dict(e, event="batch") for e in self.events]
        ok, msg = _check_batch_events(evs, "learner")
        self.assertTrue(ok, msg)

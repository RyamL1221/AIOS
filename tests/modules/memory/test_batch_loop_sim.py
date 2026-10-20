"""Closed-loop simulation tests of the batch loop (Subtask 16, Step 4).

The simulator (``aios.memory.learner.sim.run_closed_loop``) drives the
real learner policy, fast loop and batch loop against planted per-type
truth; everything is seeded and deterministic. Numbers quoted in the
assertions are recorded in docs/BATCH_LOOP.md.
"""
from __future__ import annotations

import json
import unittest

from aios.memory.learner.batch_loop import (
    BatchLoop, BatchLoopConfig, LearnerSettings, Proposal, Proposer,
)
from aios.memory.learner.fast_loop import FastLoopConfig, replay_events
from aios.memory.learner.sim import ClosedLoopConfig, run_closed_loop
from aios.memory.learner.store import LearnerStore

OPEN_STATIC = {"novelty_threshold": 1.01, "similarity_threshold": 0.0,
               "redundancy_threshold": 1.01}


def _cfg(**kw):
    return BatchLoopConfig(enabled=True, **kw)


def _value(res, key):
    return res.settings_trajectory[-1][1][key]


class ConvergenceTest(unittest.TestCase):
    """Planted optimum: conversation memories below similarity 0.5 are
    useless, conversation writes with max_sim >= 0.9 are duplicates;
    profile and task-context memories are always useful (their best
    threshold is any value that drops none of them)."""

    def test_converges_within_one_step_and_stays(self):
        for seed in (1, 2, 3):
            # The generic (usage-based) proposer on its planted pattern;
            # the cost-aware one is tested in test_batch_loop_budget_sim.
            res = run_closed_loop(
                ClosedLoopConfig(seed=seed, n_users=4, n_rounds=200,
                                 max_inject=40), _cfg(proposer="generic"),
                OPEN_STATIC)
            # Accepted settings only (a pending change may be rolled
            # back).
            traj = res.accepted_trajectory

            def ok(s):
                return (abs(s["similarity|conversation"] - 0.5) <= 0.1
                        and abs(s["novelty|conversation"] - 0.9) <= 0.1)

            first = next((i for i, (_, s) in enumerate(traj) if ok(s)),
                         None)
            self.assertIsNotNone(first, f"seed {seed} never converged: "
                                        f"{traj[-1][1]}")
            self.assertTrue(all(ok(s) for _, s in traj[first:]),
                            f"seed {seed} left the optimum")
            # No oscillation: at most 3 changes that move what is dropped
            # after convergence (empty-range moves drop nothing).
            after = [h for h in res.store.bl_history()
                     if h["kind"] in ("change", "rollback")
                     and h["core_clock"] > traj[first][0]
                     and not (h.get("evidence") or {}).get("empty")]
            self.assertLessEqual(len(after), 3, f"seed {seed}: {after}")
            # Profile / task context: (almost) never dropped.
            ret = [e for e in res.events if e["event"] == "retrieval"]
            cands = dropped = 0
            for e in ret[-200:]:
                kept = set(e["kept_ids"])
                for c in e["candidates"]:
                    if c["memory_type"] in ("profile", "task_context"):
                        cands += 1
                        dropped += c["id"] not in kept
            self.assertLessEqual(dropped / cands, 0.01, seed)
            # Quality and tokens: duplicates and useless memories gone.
            tail = res.rewards[-200:]
            head = res.rewards[:200]
            self.assertGreater(sum(tail) / len(tail), sum(head) / len(head))


class _Harmful(Proposer):
    """Tightens profile similarity into the useful range, with forged
    evidence the framework cannot see through (only the guardrail can)."""

    name = "harmful"

    def propose(self, est, cur, hist):
        p = ("similarity", next(iter(cur))[1], "profile")
        if cur[p] >= 0.5:
            return []
        return [Proposal(p, cur[p], 0.5, "tighten",
                         {"kind": "usage", "n": 1000, "p": 0.0, "lo": 0.0,
                          "hi": 0.0}, self.name)]


class HarmfulProposerTest(unittest.TestCase):

    def test_rolled_back_exactly_and_held(self):
        static = {"novelty_threshold": 1.01, "redundancy_threshold": 1.01,
                  "similarity_threshold": {"default": 0.0, "overrides": [
                      {"llm_core": "sim-model", "memory_type": "profile",
                       "value": 0.4}]}}
        for seed in range(5):
            # Profile similarity stays inside (0.43, 0.49): kept at 0.4,
            # all dropped at 0.5 (true loss ~0.45 per trial).
            res = run_closed_loop(
                ClosedLoopConfig(seed=seed, n_users=4, n_rounds=60,
                                 conversation_writes=False, sim_noise=0.01,
                                 base_sim_range={
                                     "profile": (0.45, 0.47),
                                     "task_context": (0.3, 0.6),
                                     "conversation": (0.2, 0.8)}),
                _cfg(), static, proposer=_Harmful())
            store = res.store
            hist = store.bl_history()
            changes = [h for h in hist if h["kind"] == "change"]
            rollbacks = [h for h in hist if h["kind"] == "rollback"]
            self.assertGreaterEqual(len(rollbacks), 1)
            # Every harmful change that reached its guardrail was rolled
            # back (the last may still be pending), none accepted.
            pending = (store.bl_state("sim-model") or {}).get("pending")
            self.assertEqual(len(rollbacks) + (1 if pending else 0),
                             len(changes), seed)
            self.assertFalse([h for h in hist if h["kind"] == "accept"])
            for c, r in zip(changes, rollbacks):
                before = store.bl_version_settings("sim-model",
                                                   c["version"] - 1)
                after = store.bl_version_settings("sim-model", r["version"])
                self.assertEqual(before, after)     # restored exactly
                self.assertEqual(after["similarity|profile"], 0.4)
            # Held for `cooldown` batches after each rollback.
            batches = [e for e in res.events if e["event"] == "batch"]
            for r in rollbacks:
                held = [e for e in batches
                        if r["batch_index"] < e["batch_index"]
                        <= r["batch_index"] + 3]
                for e in held:
                    self.assertIsNone(e["applied"])
                    self.assertTrue(all(
                        p["reason"] == "parameter on cooldown"
                        for p in e["proposals"]))
            # Back to the initial value, unless a harmful change is
            # pending when the run ends.
            self.assertEqual(store.bl_settings(), (
                {("similarity", "sim-model", "profile"): 0.5}
                if pending else {}))


class _Neutral(Proposer):
    """Moves a parameter that changes nothing in the simulator (there
    are no redundancy pairs), back and forth: every guardrail verdict
    is on a change with no true effect. ``tighten_only`` steps the
    threshold down 0.1 at a time (non-inferiority verdicts only; a
    cost-aware loosening must instead show a gain)."""

    name = "neutral"

    def __init__(self, tighten_only=False):
        self.tighten_only = tighten_only

    def propose(self, est, cur, hist):
        p = ("redundancy", next(iter(cur))[1], "")
        tight = {"kind": "usage", "n": 1000, "p": 0.0, "lo": 0.0,
                 "hi": 0.0}
        if self.tighten_only:
            v = cur[p]
            new = 0.93 if v >= 1.0 else round(v - 0.1, 6)
            return ([Proposal(p, v, new, "tighten", tight, self.name)]
                    if new >= 0 else [])
        if cur[p] >= 1.0:
            return [Proposal(p, cur[p], 0.93, "tighten", tight,
                             self.name)]
        return [Proposal(p, cur[p], 1.01, "loosen",
                         {"kind": "miss", "n": 1000, "p": 1.0, "lo": 1.0,
                          "hi": 1.0}, self.name)]


def false_rollback_rate(cfg, seeds=50, rounds=100, tighten_only=False):
    decisions = rollbacks = 0
    for seed in range(seeds):
        res = run_closed_loop(
            ClosedLoopConfig(seed=seed, n_users=4, n_rounds=rounds,
                             conversation_writes=False),
            cfg, OPEN_STATIC, proposer=_Neutral(tighten_only))
        hist = res.store.bl_history()
        decisions += sum(h["kind"] in ("accept", "rollback") for h in hist)
        rollbacks += sum(h["kind"] == "rollback" for h in hist)
    return rollbacks / decisions, decisions


class FalseRollbackTest(unittest.TestCase):
    """Reward noise like pm_v1's (per-trial SD ~0.45-0.5)."""

    def test_default_guardrail_bounds_false_rollbacks(self):
        # Defaults: 40 vs 80 trials, epsilon 0.25, one-sided 90% bound,
        # non-inferiority verdicts (tightenings). The generic proposer's
        # rule (loosenings judged by non-inferiority too) recorded 0.114
        # over 325 decisions; the cost-aware default on tightenings
        # gives the same test (docs/BATCH_LOOP.md).
        rate, n = false_rollback_rate(_cfg(
            explore_rate=0.0, cooldown=0, proposer="generic"))
        self.assertGreater(n, 150)
        self.assertLessEqual(rate, 0.15)
        rate, n = false_rollback_rate(_cfg(explore_rate=0.0, cooldown=0),
                                      rounds=150, tighten_only=True)
        self.assertGreater(n, 150)
        self.assertLessEqual(rate, 0.15)

    def test_cost_aware_loosening_must_show_a_gain(self):
        # A no-effect loosening adds tokens and buys nothing: under the
        # cost-aware rule (lower bound >= 0) it is rejected about 90%
        # of the time (accepted at about 1 - guard_level).
        rate, n = false_rollback_rate(_cfg(explore_rate=0.0, cooldown=0),
                                      seeds=20)
        self.assertGreater(n, 50)
        self.assertGreater(rate, 0.4)

    def test_narrow_windows_roll_back_most_null_changes(self):
        # The first defaults, 20 vs 20 trials and epsilon 0.15: recorded
        # 0.668 over 581 decisions; why the defaults changed.
        rate, n = false_rollback_rate(_cfg(
            explore_rate=0.0, cooldown=0, guard_window=20,
            reference_window=20, epsilon=0.15, proposer="generic"))
        self.assertGreater(n, 300)
        self.assertGreater(rate, 0.5)


class ExplorationTest(unittest.TestCase):

    def test_share_capped_and_out_of_guardrail_windows(self):
        static = {"novelty_threshold": 0.8, "similarity_threshold": 0.2,
                  "redundancy_threshold": 0.9}
        res = run_closed_loop(
            ClosedLoopConfig(seed=4, n_users=4, n_rounds=100,
                             max_inject=40), _cfg(explore_rate=0.05),
            static)
        explores = [e for e in res.events if e["event"] == "explore"]
        self.assertGreater(len(explores), 5)
        self.assertLessEqual(len(explores) / res.trials, 0.05)
        # Running share never exceeds the cap either.
        rows = res.store.bl_trials("sim-model")
        n_exp = 0
        for i, row in enumerate(rows, 1):
            n_exp += row["explore"]
            self.assertLessEqual(n_exp, 0.05 * i + 1e-9)
        # Each guardrail used only non-exploration trials: recompute
        # its post window from the ledger.
        guards = [e["guardrail"] for e in res.events
                  if e["event"] == "batch" and e["guardrail"]]
        self.assertTrue(guards)
        changes = {h["proposal_id"]: h for h in res.store.bl_history()
                   if h["kind"] == "change"}
        checked_window_with_explore = False
        for g in guards:
            v = changes[g["proposal_id"]]["version"]
            under = [r for r in rows if r["settings_version"] == v]
            clean = [r for r in under if not r["explore"]][: g["n_post"]]
            self.assertEqual(len(clean), g["n_post"])
            self.assertAlmostEqual(
                sum(r["reward"] for r in clean) / len(clean),
                g["mean_post"], places=5)
            last = clean[-1]["core_clock"]
            if any(r["explore"] and r["core_clock"] <= last for r in under):
                checked_window_with_explore = True
        self.assertTrue(checked_window_with_explore)


class ChangePointTest(unittest.TestCase):

    def test_readapts_after_the_useful_range_widens(self):
        # Conversation memories become useful from similarity 0.25 (was
        # 0.5) at trial 900; the learner loosens back.
        res = run_closed_loop(
            ClosedLoopConfig(seed=5, n_users=4, n_rounds=375, max_inject=40,
                             change_points=((900, "conversation", 0.25),)),
            _cfg(proposer="generic"), OPEN_STATIC)
        traj = res.settings_trajectory
        at_change = [s for c, s in traj if c <= 900][-1]
        self.assertGreaterEqual(at_change["similarity|conversation"], 0.4)
        self.assertLessEqual(abs(_value(res, "similarity|conversation")
                                 - 0.25), 0.1)


class ReplayTest(unittest.TestCase):

    def test_replay_reproduces_the_settings_trajectory(self):
        static = {"novelty_threshold": 0.8, "similarity_threshold": 0.2,
                  "redundancy_threshold": 0.9}
        cfg = _cfg()
        res = run_closed_loop(ClosedLoopConfig(seed=6, n_users=4,
                                               n_rounds=80, max_inject=40),
                              cfg, static)
        self.assertTrue(any(e["event"] == "explore" for e in res.events))
        self.assertTrue(any(h["kind"] == "change"
                            for h in res.store.bl_history()))
        offline = LearnerStore(":memory:")
        fl = FastLoopConfig(enabled=True)
        loop = BatchLoop(offline, cfg, fl, LearnerSettings(static))
        replay_events(res.events, offline, config=fl,
                      trial_hooks=[loop.on_trial_applied])
        for snap in ("batch_loop_snapshot", "fast_loop_snapshot"):
            self.assertEqual(
                json.dumps(getattr(res.store, snap)(), sort_keys=True),
                json.dumps(getattr(offline, snap)(), sort_keys=True), snap)


if __name__ == "__main__":
    unittest.main()

"""Token-budget closed-loop simulation (Subtask 16 follow-up).

The pm_v1 pattern planted in the simulator: conversation memories are
moderately useful (usage 0.4, little value), numerous, similar to the
query and long (490 tokens); profile and task context are very useful
and short but less similar. Injection fills a 2,000-token budget in
similarity order, so conversation memories displace profile and task
context, as in the gpt-4o pilot. The oracle drops conversation
memories (similarity 1.01 for conversation, Headroom condition C).
"""
from __future__ import annotations

import statistics as st
import unittest

from aios.memory.learner.batch_loop import BatchLoopConfig, GenericProposer
from aios.memory.learner.sim import ClosedLoopConfig, run_closed_loop

TUNED = {"novelty_threshold": 1.01, "similarity_threshold": 0.0,
         "redundancy_threshold": 1.01}
ORACLE = {"novelty_threshold": 1.01, "redundancy_threshold": 1.01,
          "similarity_threshold": {"default": 0.0, "overrides": [
              {"llm_core": "sim-model", "memory_type": "conversation",
               "value": 1.01}]}}
# Conversation base similarity is at most 0.7 (+ noise): from 0.8 every
# conversation candidate is dropped, so 0.8 is the oracle's effective
# value and "within one step" (max_step 0.1) is >= 0.7.
ORACLE_SIM = 0.8
STEP = 0.1


def pm_v1(seed: int, users: int = 80, **kw) -> ClosedLoopConfig:
    """Sessions of 12 interactions, one user after another (as the
    harness replays pm_v1): conversation memories pile up within a
    session and displace profile / task context after ~4 turns.
    Keyword arguments override the planted values."""
    base = dict(
        seed=seed, n_users=users, n_rounds=12, user_major=True,
        max_inject=10, token_budget=2000,
        step_at={"profile": 0.0, "task_context": 0.0, "conversation": 0.0},
        p_high={"profile": 0.9, "task_context": 0.8, "conversation": 0.4},
        p_low={"profile": 0.9, "task_context": 0.8, "conversation": 0.4},
        base_sim_range={"profile": (0.3, 0.45),
                        "task_context": (0.3, 0.45),
                        "conversation": (0.5, 0.7)},
        conv_max_sim_range=(0.3, 0.9), dup_at=0.95,
        tokens={"profile": 60, "task_context": 130, "conversation": 490},
        gain_by_type={"profile": 0.8, "task_context": 0.8,
                      "conversation": 0.15})
    base.update(kw)
    return ClosedLoopConfig(**base)


def pm_v2(seed: int, users: int = 80) -> ClosedLoopConfig:
    """Conversation memories ARE needed: useful 80% of the time and
    worth more than profile / task context, so dropping them costs
    quality (each one dropped ~0.4 of mean reward)."""
    return pm_v1(seed, users,
                 p_high={"profile": 0.9, "task_context": 0.8,
                         "conversation": 0.8},
                 p_low={"profile": 0.9, "task_context": 0.8,
                        "conversation": 0.8},
                 gain_by_type={"profile": 0.1, "task_context": 0.1,
                               "conversation": 0.5})


def static_reward(seed: int, static) -> float:
    res = run_closed_loop(pm_v1(seed), BatchLoopConfig(
        enabled=True, explore_rate=0.0, batch_size=10 ** 6), static)
    return st.mean(res.rewards[-200:])


def drops_conversation(settings) -> bool:
    return settings["similarity|conversation"] >= ORACLE_SIM - STEP - 1e-9


class PilotReproductionTest(unittest.TestCase):

    def test_generic_proposer_reproduces_the_pilot(self):
        cfg = BatchLoopConfig(enabled=True)
        res = run_closed_loop(pm_v1(1), cfg, TUNED,
                              proposer=GenericProposer(cfg, 0.02))
        changes = [h for h in res.store.bl_history()
                   if h["kind"] == "change"]
        self.assertTrue(changes)
        # Only free moves; the guardrail never decides.
        self.assertTrue(all(h["evidence"].get("empty") for h in changes))
        self.assertFalse([h for h in res.store.bl_history()
                          if h["kind"] == "rollback"])
        self.assertFalse(drops_conversation(res.accepted_trajectory[-1][1]))
        learner = st.mean(res.rewards[-200:])
        self.assertGreater(static_reward(1, ORACLE) - learner, 0.5)
        self.assertLess(abs(learner - static_reward(1, TUNED)), 0.15)


class DefaultProposerTest(unittest.TestCase):
    """The cost-aware proposer (the default)."""

    def test_reaches_within_one_step_of_the_oracle(self):
        for seed in (1, 2, 3):
            res = run_closed_loop(pm_v1(seed), BatchLoopConfig(enabled=True),
                                  TUNED)
            final = res.accepted_trajectory[-1][1]
            self.assertTrue(drops_conversation(final), (seed, final))
            self.assertLess(static_reward(seed, ORACLE)
                            - st.mean(res.rewards[-240:]), 0.25, seed)
            # Fewer tokens than the tuned settings by far.
            self.assertLess(st.mean(res.tokens[-240:]), 600, seed)
            # Each guarded decision records estimated vs realized tokens.
            guards = [h["guardrail"] for h in res.store.bl_history()
                      if h["kind"] in ("accept", "rollback")
                      and h.get("guardrail")]
            self.assertTrue(guards)
            for g in guards:
                self.assertIn("realized_token_change", g)
                self.assertIn("est_token_change", g)

    def test_keeps_needed_conversation_memories(self):
        # pm_v2-like: conversation memories carry most of the value.
        # Tightening that drops the conversation memories that fit the
        # budget costs quality, so the guardrail rejects it; only
        # low-ranked ones (which rarely fit) may go.
        for seed in (1, 2, 3):
            res = run_closed_loop(pm_v2(seed), BatchLoopConfig(enabled=True),
                                  TUNED)
            final = res.accepted_trajectory[-1][1]
            self.assertLessEqual(final["similarity|conversation"], 0.6,
                                 (seed, final))
            hist = res.store.bl_history()
            deep = [h for h in hist if h["kind"] == "accept"
                    and h["parameter"][0] == "similarity"
                    and h["parameter"][2] == "conversation"
                    and h["value"] > 0.6]
            self.assertFalse(deep, seed)
            self.assertTrue([h for h in hist if h["kind"] == "rollback"],
                            seed)


def always_used(seed: int, users: int = 40, **kw) -> ClosedLoopConfig:
    """Known issue 34 (second pilot): profile and task context are used
    on nearly every trial, cheap (90 / 130 tokens) and essential
    (removing the profile costs ~1.0 of reward), with scores in a
    narrow band (0.44-0.50, low noise) that one similarity step crosses,
    as the gpt-4o profile scores did. A cost-aware tightening saves
    under 150 tokens per trial and removes ~90% of the type."""
    base = dict(
        conversation_writes=False, token_budget=None, sim_noise=0.015,
        p_high={"profile": 0.97, "task_context": 0.9,
                "conversation": 0.4},
        p_low={"profile": 0.97, "task_context": 0.9, "conversation": 0.4},
        base_sim_range={"profile": (0.44, 0.5),
                        "task_context": (0.44, 0.5),
                        "conversation": (0.5, 0.7)},
        gain_by_type={"profile": 1.2, "task_context": 0.8,
                      "conversation": 0.15},
        tokens={"profile": 90, "task_context": 130, "conversation": 490})
    base.update(kw)
    return pm_v1(seed, users, **base)


def harmful_exposures(res, memory_type: str):
    """Non-exploration trials run under each rolled-back tightening of
    ``memory_type`` (the harm the guardrail let through before it
    decided)."""
    hist = res.store.bl_history()
    rolled = {h["proposal_id"] for h in hist if h["kind"] == "rollback"}
    trials = res.store.bl_trials("sim-model")
    out = []
    for h in hist:
        if (h["kind"] == "change" and h["proposal_id"] in rolled
                and h["parameter"][2] == memory_type
                and h.get("direction") == "tighten"):
            out.append(sum(1 for t in trials if not t["explore"]
                           and t["settings_version"] == h["version"]))
    return out


class AlwaysUsedTypeTest(unittest.TestCase):
    """A tightening that removes an always-used, essential type must not
    run for a full guardrail window, nor be retried after rollback."""

    def test_harmful_removal_is_short_and_not_repeated(self):
        for seed in range(5):
            res = run_closed_loop(always_used(seed),
                                  BatchLoopConfig(enabled=True), TUNED)
            for mt in ("profile", "task_context"):
                exp = harmful_exposures(res, mt)
                self.assertLessEqual(len(exp), 1, (seed, mt, exp))
                self.assertTrue(all(n <= 20 for n in exp),
                                (seed, mt, exp))


if __name__ == "__main__":
    unittest.main()

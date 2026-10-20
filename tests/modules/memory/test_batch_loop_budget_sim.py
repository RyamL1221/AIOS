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


def pm_v1(seed: int, rounds: int = 250, **kw) -> ClosedLoopConfig:
    return ClosedLoopConfig(
        seed=seed, n_users=4, n_rounds=rounds, max_inject=10,
        token_budget=2000,
        step_at={"profile": 0.0, "task_context": 0.0, "conversation": 0.0},
        p_high={"profile": 0.9, "task_context": 0.8, "conversation": 0.4},
        p_low={"profile": 0.9, "task_context": 0.8, "conversation": 0.4},
        base_sim_range={"profile": (0.3, 0.45),
                        "task_context": (0.3, 0.45),
                        "conversation": (0.5, 0.7)},
        conv_max_sim_range=(0.3, 0.9), dup_at=0.95,
        tokens={"profile": 60, "task_context": 130, "conversation": 490},
        gain_by_type={"profile": 0.8, "task_context": 0.8,
                      "conversation": 0.15}, **kw)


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

    def test_reaches_within_one_step_of_the_oracle(self):
        res = run_closed_loop(pm_v1(1), BatchLoopConfig(enabled=True),
                              TUNED)
        final = res.accepted_trajectory[-1][1]
        self.assertTrue(drops_conversation(final), final)
        self.assertLess(static_reward(1, ORACLE)
                        - st.mean(res.rewards[-200:]), 0.25)


if __name__ == "__main__":
    unittest.main()

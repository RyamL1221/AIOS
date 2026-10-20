"""Misses of memories cut by the injector's token budget (Subtask 16
follow-up). A candidate both retrieve gates kept but the token budget /
max_memories left out is attributed ``injection_gate`` (as a redundancy
drop is); the fast loop now records it in a ``budget`` gate bin and
credits its misses there, so the displacement is visible to the batch
loop (before, an ``injection_gate`` miss that was not a redundancy drop
was credited nowhere)."""
import unittest

from aios.memory.learner.attribution import attribute_misses
from aios.memory.learner.fast_loop import FastLoopConfig, apply_trial
from aios.memory.learner.store import FL_MICRO, GATE_BUDGET, LearnerStore

PROFILE = '{"preferred_tools": ["Jira"]}'


def _events(miss_attribution=None):
    common = {"run_id": "r", "trial_id": "0", "user_id": "u",
              "llm_core": "m"}
    ev = [
        dict(common, event="write", ts=1, memory_type="profile",
             decision="admit", memory_id="p1", memory_text=PROFILE),
        dict(common, event="write", ts=1.1, memory_type="conversation",
             decision="admit", memory_id="c1", memory_text="long chat"),
        dict(common, event="retrieval", ts=2, kept_ids=["c1", "p1"],
             candidates=[
                 {"id": "c1", "score": 0.7, "text": "long chat",
                  "memory_type": "conversation"},
                 {"id": "p1", "score": 0.4, "text": PROFILE,
                  "memory_type": "profile"}]),
        # The budget fitted only the conversation memory.
        dict(common, event="injection", ts=3,
             injected=[{"id": "c1", "text": "long chat"}],
             redundancy_drops=[], redundancy_pairwise=[],
             memory_block_tokens=490),
        dict(common, event="reward", ts=4, reward_value=3.0,
             missing_facts=[{"fact_id": "f1",
                             "text": "The user prefers the tool Jira.",
                             "category": "profile_tool", "value": "Jira"}]),
    ]
    if miss_attribution:
        ev.append(dict(common, event="miss", ts=5, fact_id="f1",
                       fact_text="The user prefers the tool Jira.",
                       fact_category="profile_tool",
                       attribution=miss_attribution,
                       matched_memory_id="p1", match_score=0.9,
                       match_rule="value", fact_value="Jira"))
    return ev


class BudgetCutAttributionTest(unittest.TestCase):

    def test_budget_cut_is_attributed_injection_gate(self):
        ev = _events()
        out = attribute_misses(
            ev, [], ev[-1]["missing_facts"],
            scorer=lambda fact, text: (0.0, 0.0))
        self.assertEqual(out[0].attribution, "injection_gate")
        self.assertEqual(out[0].matched_memory_id, "p1")

    def test_fast_loop_credits_the_budget_bin(self):
        store = LearnerStore(":memory:")
        cfg = FastLoopConfig(enabled=True)
        apply_trial(store, None, _events("injection_gate"), config=cfg)
        rows = [r for r in store.list_gate_bins(GATE_BUDGET)]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual((row["memory_type"], row["dropped"],
                          row["dropped_then_missed"]),
                         ("profile", 1, 1))
        self.assertEqual(row["dropped_then_missed_w"],
                         int(round(cfg.miss_weight("profile_tool")
                                   * FL_MICRO)))
        # The injected conversation memory is not a budget cut.
        self.assertNotIn("conversation", [r["memory_type"] for r in rows])


if __name__ == "__main__":
    unittest.main()

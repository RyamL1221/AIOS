"""Tests for scripts/rejudged_misses.py (Subtask 15): majority-voted
re-judged missing facts written into a log copy with miss events."""
import unittest

from scripts.rejudged_misses import majority_missing, with_misses

RESP = "Focus on the dashboard."


def _audit(verdicts):
    """One re-judge row per replicate; verdicts: list of (relevant,
    reflected) for the single real fact."""
    return [{"response": RESP, "judge_failed": False, "facts": [
        {"fact_id": "f1", "text": "The user prefers the tool Jira.",
         "category": "profile_tool", "is_decoy": False,
         "relevant": rel, "reflected": ref},
        {"fact_id": "d1", "text": "The user prefers the tool Blender.",
         "category": "decoy", "is_decoy": True,
         "relevant": True, "reflected": False},
    ]} for rel, ref in verdicts]


def _log():
    common = {"run_id": "r", "trial_id": "0", "user_id": "u",
              "llm_core": "q"}
    return [
        {**common, "event": "write", "ts": 1, "memory_type": "profile",
         "decision": "admit", "memory_id": "p1",
         "memory_text": '{"preferred_tools": ["Jira"]}'},
        {**common, "event": "retrieval", "ts": 2,
         "candidates": [{"id": "p1", "score": 0.4,
                         "text": '{"preferred_tools": ["Jira"]}'}],
         "kept_ids": []},
        {**common, "event": "injection", "ts": 3, "injected": []},
        {**common, "event": "response", "ts": 4, "response_text": RESP},
        {**common, "event": "reward", "ts": 5, "reward_value": 3.0,
         "missing_facts": []},
        {**common, "event": "store_count", "ts": 6, "stored_count": 1},
    ]


class RejudgedMissesTest(unittest.TestCase):

    def test_majority_vote_and_decoys_ignored(self):
        self.assertEqual(
            [f["fact_id"] for f in majority_missing(
                _audit([(True, False)] * 4 + [(False, False)] * 2))[RESP]],
            ["f1"])
        self.assertNotIn(RESP, majority_missing(
            _audit([(True, False)] * 2 + [(True, True)] * 4)))

    def test_miss_events_follow_the_reward(self):
        missing = majority_missing(_audit([(True, False)] * 6))
        out = with_misses(_log(), missing)
        kinds = [e["event"] for e in out]
        self.assertEqual(kinds, ["write", "retrieval", "injection",
                                 "response", "reward", "miss",
                                 "store_count"])
        reward = out[4]
        self.assertEqual(reward["missing_facts"][0]["value"], "Jira")
        miss = out[5]
        self.assertEqual(miss["fact_id"], "f1")
        self.assertEqual(miss["attribution"], "retrieval_gate")
        self.assertEqual(miss["matched_memory_id"], "p1")
        self.assertEqual(miss["trial_id"], "0")


if __name__ == "__main__":
    unittest.main()

"""The pilot report's pre-registered verdicts, learning curve and
settings trajectory (Subtask 16, Step 6)."""
import os
import shutil
import tempfile
import unittest

from aios.memory.learner.batch_loop import BatchLoopConfig
from aios.memory.learner.sim import ClosedLoopConfig, run_closed_loop
from aios.memory.learner.store import LearnerStore
from scripts import pilot_report as pr


def _scores(base, n=240, jitter=0.0):
    return {i: base + (jitter if i % 2 else -jitter) for i in range(n)}


class VerdictTest(unittest.TestCase):

    def _runs(self, l3_tokens, t_tokens):
        return {"L3": {"block_tokens": l3_tokens},
                "T": {"block_tokens": t_tokens}}

    def test_must_and_target(self):
        traj = {"initial": {"similarity|conversation": 0.0,
                            "novelty|conversation": 1.01},
                "final": {"similarity|conversation": 0.3,
                          "novelty|conversation": 1.01}}
        v = pr.verdicts(self._runs(300, 1400),
                        {"T": _scores(4.1, jitter=0.5),
                         "L3": _scores(4.6, jitter=0.5),
                         "C": _scores(4.8, jitter=0.5)}, traj)
        self.assertTrue(v["must"])
        self.assertTrue(v["target"])
        # Worse than T by more than the margin, more tokens, not
        # tightened: every criterion fails.
        traj["final"]["similarity|conversation"] = 0.0
        v = pr.verdicts(self._runs(1500, 1400),
                        {"T": _scores(4.6, jitter=0.5),
                         "L3": _scores(4.0, jitter=0.5),
                         "C": _scores(4.8, jitter=0.5)}, traj)
        self.assertFalse(v["must_1_noninferior_to_T"]["pass"])
        self.assertFalse(v["must_2_fewer_block_tokens_than_T"]["pass"])
        self.assertFalse(v["target_1_within_margin_of_C"]["pass"])
        self.assertFalse(v["target_2_conversation_tightened"]["pass"])
        self.assertFalse(v["must"])
        # Novelty lowered alone counts as tightening.
        traj["final"]["novelty|conversation"] = 0.9
        self.assertTrue(pr.verdicts({}, {}, traj)[
            "target_2_conversation_tightened"]["pass"])

    def test_learning_curve_blocks(self):
        sc = {i: {"score": 1.0 if i < 20 else 5.0} for i in range(40)}
        self.assertEqual(pr.learning_curve({"L1": sc}), {"L1": [1.0, 5.0]})


class TrajectoryTest(unittest.TestCase):

    def test_free_moves_apart_from_guarded_changes(self):
        d = tempfile.mkdtemp(prefix="pilot_rep_")
        try:
            path = os.path.join(d, "s.sqlite")
            static = {"novelty_threshold": 1.01,
                      "similarity_threshold": 0.0,
                      "redundancy_threshold": 1.01}
            res = run_closed_loop(
                ClosedLoopConfig(seed=1, n_users=4, n_rounds=120,
                                 max_inject=40),
                BatchLoopConfig(enabled=True), static,
                store=LearnerStore(path))
            res.store.close()
            t = pr.settings_trajectory(path, "sim-model")
            self.assertTrue(t["free_moves"])
            self.assertTrue(all(c["evidence"].get("empty")
                                for c in t["free_moves"]))
            self.assertTrue(all(not (c["evidence"] or {}).get("empty")
                                for c in t["guarded_changes"]))
            self.assertEqual(t["trials"], 480)
            self.assertIsNotNone(t["final"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

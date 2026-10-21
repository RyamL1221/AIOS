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


class BaselineTagTest(unittest.TestCase):
    """The second pilot reuses the first pilot's A / T / C runs."""

    def test_baselines_from_another_tag(self):
        import json
        d = tempfile.mkdtemp(prefix="pilot_tags_")
        old_root = pr._ROOT
        try:
            pr._ROOT = d

            def run(tag, name, score):
                art = os.path.join(d, "logs", "pilot", tag)
                os.makedirs(art, exist_ok=True)
                res = os.path.join(d, f"res_{tag}_{name}")
                os.makedirs(res)
                with open(os.path.join(res, "results_x.json"), "w") as fh:
                    json.dump({"conditions": [{"trials": [
                        {"trial_index": 0, "interaction_index": 0,
                         "profile_usage_score": score,
                         "task_usage_score": score,
                         "integration_score": score}]}]}, fh)
                ep = os.path.join(d, f"{tag}_{name}.jsonl")
                open(ep, "w").close()
                with open(os.path.join(art, f"done_m_{name}.json"),
                          "w") as fh:
                    json.dump({"results_dir": res, "episode_log": ep,
                               "sidecar": os.path.join(art, "x.sqlite")},
                              fh)

            for name, score in (("A", 3), ("T", 4), ("C", 5)):
                run("first", name, score)
            run("second", "L1", 4)
            run("second", "A", 1)       # ignored: A comes from "first"
            data = pr.load("second", "m", baseline_tag="first")
            self.assertEqual(sorted(data["runs"]), ["A", "C", "L1", "T"])
            self.assertEqual(data["runs"]["A"]["mean"], 3.0)
            self.assertEqual(data["runs"]["L1"]["mean"], 4.0)
        finally:
            pr._ROOT = old_root
            shutil.rmtree(d, ignore_errors=True)


class AnchorColumnTest(unittest.TestCase):
    """The guarded-decision table shows the anchor's own margin."""

    def test_anchor_margin_in_the_table(self):
        g = {"diff": -0.1, "lower_bound": -0.2, "accept": True,
             "anchor": {"diff": -0.2, "lower_bound": -0.3,
                        "epsilon": 0.35, "accept": True}}
        rep = {"model": "m", "runs": {}, "paired": {},
               "learning_curve": {},
               "trajectory": {"batches": 1, "explore_trials": 0,
                              "trials": 40, "explore_share": 0.0,
                              "pending": None, "free_moves": [],
                              "initial": {}, "final": {},
                              "guarded_changes": [{
                                  "core_clock": 20,
                                  "parameter": "similarity|conversation",
                                  "from": 0.0, "to": 0.1,
                                  "outcome": "accept", "guardrail": g,
                                  "evidence": {}}]},
               "verdicts": {k: {"pass": False} for k in (
                   "must_1_noninferior_to_T",
                   "must_2_fewer_block_tokens_than_T",
                   "target_1_within_margin_of_C",
                   "target_2_conversation_tightened")}}
        rep["verdicts"].update(must=False, target=False)
        self.assertIn("| -0.3 (-0.35) |", pr.format_markdown(rep))


class EarlyOutcomeTest(unittest.TestCase):
    """An early rollback is reported as such in the trajectory."""

    def test_early_outcome(self):
        d = tempfile.mkdtemp(prefix="pilot_early_")
        try:
            path = os.path.join(d, "s.sqlite")
            store = LearnerStore(path)
            store.bl_apply("m", {"version": 1}, settings={}, versions={},
                           history=[
                               {"kind": "change", "proposal_id": "p",
                                "parameter": ["similarity", "m",
                                              "profile"],
                                "from_value": 0.34, "value": 0.54,
                                "direction": "tighten", "evidence": {},
                                "version": 1, "core_clock": 600,
                                "batch_index": 30},
                               {"kind": "rollback", "proposal_id": "p",
                                "parameter": ["similarity", "m",
                                              "profile"],
                                "value": 0.34, "version": 2,
                                "guardrail": {"early": True},
                                "core_clock": 610, "batch_index": 31}])
            store.close()
            t = pr.settings_trajectory(path, "m")
            self.assertEqual(t["guarded_changes"][0]["outcome"],
                             "rolled back early")
        finally:
            shutil.rmtree(d, ignore_errors=True)

"""The pilot driver's run configs match the pre-registered design
(Subtask 16, Step 6): A gates off, T the tuned thresholds, C the
headroom oracle, L the learner from T with the default batch loop."""
import os
import unittest

import yaml

from aios.memory.gating import build_gate_policy
from aios.memory.learner.batch_loop import BatchLoopConfig
from scripts import pilot_runs

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                     ".."))


class PilotConfigTest(unittest.TestCase):

    def setUp(self):
        with open(os.path.join(_ROOT, "aios", "config",
                               "config.yaml.example")) as fh:
            self.base = fh.read()

    def test_every_run_matches_the_design(self):
        for run in pilot_runs.RUNS:
            text = pilot_runs.build_run_config(self.base, run, "/tmp/s.db")
            pilot_runs.check_run_config(text, run, self.base)
        mem = lambda r: yaml.safe_load(pilot_runs.build_run_config(
            self.base, r, "/tmp/s.db"))["memory"]
        self.assertEqual(build_gate_policy(mem("A"))[1], "none")
        self.assertEqual(build_gate_policy(mem("T"))[1], "static")
        l3 = mem("L3")
        self.assertEqual(BatchLoopConfig.from_config(l3),
                         BatchLoopConfig(enabled=True))
        self.assertEqual(l3["gate_learner"]["sidecar_path"], "/tmp/s.db")
        self.assertEqual(pilot_runs.METHOD["L2"], "kernel_shared_learner")

    def test_learner_settings_start_at_t(self):
        policy, _ = build_gate_policy(yaml.safe_load(
            pilot_runs.build_run_config(self.base, "L1", "/x"))["memory"])
        static = yaml.safe_load(pilot_runs.build_run_config(
            self.base, "T", "/x"))["memory"]["static_thresholds"]
        from aios.memory.static_thresholds import resolve_threshold
        for mt in ("profile", "task_context", "conversation"):
            self.assertEqual(
                policy.settings.value("similarity", "gpt-4o", mt),
                resolve_threshold(static["similarity_threshold"], "gpt-4o",
                                  "", mt))
            self.assertEqual(
                policy.settings.value("novelty", "gpt-4o", mt),
                resolve_threshold(static["novelty_threshold"], "gpt-4o",
                                  mt, mt))
        self.assertEqual(policy.settings.value("redundancy", "gpt-4o", ""),
                         0.771)


if __name__ == "__main__":
    unittest.main()

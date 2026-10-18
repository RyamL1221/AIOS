"""The smoke suite's learner mode and the episode checker's batch-loop
check on a real (simulated) learner run (Subtask 16)."""
import json
import os
import shutil
import tempfile
import unittest

import yaml

from aios.memory.learner.batch_loop import BatchLoopConfig
from aios.memory.learner.sim import ClosedLoopConfig, run_closed_loop
from aios.memory.learner.store import LearnerStore
from scripts import e2e_smoke
from scripts.check_episodes import check_batch_loop, check_events

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                     ".."))
STATIC = {"novelty_threshold": 0.8, "similarity_threshold": 0.2,
          "redundancy_threshold": 0.9}


def _example():
    with open(os.path.join(_ROOT, "aios", "config",
                           "config.yaml.example")) as fh:
        return fh.read()


class LearnerConfigTest(unittest.TestCase):

    def test_learner_mode_config(self):
        text = e2e_smoke.build_mode_config(_example(), "learner",
                                           sidecar_path="/tmp/x.sqlite")
        e2e_smoke._assert_config_consistent(text, "learner")
        mem = yaml.safe_load(text)["memory"]
        self.assertEqual(mem["gate_policy"]["mode"], "learner")
        self.assertTrue(mem["gate_learner"]["fast_loop"]["enabled"])
        bl = BatchLoopConfig.from_config(mem)
        self.assertEqual((bl.enabled, bl.batch_size, bl.guard_window,
                          bl.explore_rate), (True, 2, 2, 0.25))
        self.assertIn("learner", e2e_smoke.MODES)
        self.assertEqual(e2e_smoke._METHOD_FOR_MODE["learner"],
                         "kernel_shared_learner")
        # Other modes leave the batch loop as the baseline has it (off).
        static = yaml.safe_load(e2e_smoke.build_mode_config(
            _example(), "static", sidecar_path="/tmp/x.sqlite"))["memory"]
        self.assertFalse(BatchLoopConfig.from_config(static).enabled)


class LearnerChecksTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="learner_check_")
        self.sidecar = os.path.join(self.dir, "online.sqlite")
        self.mem = {"static_thresholds": STATIC, "gate_learner": {
            "fast_loop": {"enabled": True},
            "batch_loop": {"enabled": True}}}
        res = run_closed_loop(
            ClosedLoopConfig(seed=6, n_users=4, n_rounds=40, max_inject=40),
            BatchLoopConfig.from_config(self.mem), STATIC,
            store=LearnerStore(self.sidecar))
        res.store.close()
        self.events = res.events
        self.log = os.path.join(self.dir, "run.jsonl")
        with open(self.log, "w") as fh:
            for e in self.events:
                fh.write(json.dumps(e) + "\n")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_batch_loop_check_passes_and_catches_drift(self):
        ok, detail = check_batch_loop(self.events, self.sidecar, self.mem)
        self.assertTrue(ok, detail)
        self.assertIn("online == replay", detail)
        # A batch event that claims a different change: inconsistent.
        bad = json.loads(json.dumps(self.events))
        b = next(e for e in bad if e["event"] == "batch" and e["applied"])
        b["applied"] = "made-up"
        ok, detail = check_batch_loop(bad, self.sidecar, self.mem)
        self.assertFalse(ok)
        self.assertIn("history changes", detail)

    def test_smoke_learner_check(self):
        report = check_events(self.events, "learner",
                              fast_loop_sidecar=self.sidecar,
                              explore_rate=0.05, memory_config=self.mem)
        names = {r.name: r for r in report.results}
        for n in ("batch_events", "explore_share", "batch_loop"):
            self.assertTrue(names[n].passed, (n, names[n].detail))
        ok, detail = e2e_smoke._check_learner(self.log, report)
        self.assertTrue(ok, detail)
        self.assertIn("batch(es)", detail)


if __name__ == "__main__":
    unittest.main()

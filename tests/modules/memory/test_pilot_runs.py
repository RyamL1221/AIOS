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


class ResumeTest(unittest.TestCase):
    """An interrupted learner pass is re-run on a sidecar rebuilt from
    the finished passes' logs: equal to the state they left online."""

    def test_rebuilt_sidecar_equals_the_online_one(self):
        import json
        import shutil
        import tempfile
        from aios.memory.learner.sim import ClosedLoopConfig, run_closed_loop
        from aios.memory.learner.store import LearnerStore
        from scripts import e2e_smoke

        with open(os.path.join(_ROOT, "aios", "config",
                               "config.yaml.example")) as fh:
            base = fh.read()
        d = tempfile.mkdtemp(prefix="pilot_resume_")
        old = e2e_smoke.EPISODE_DIR
        try:
            e2e_smoke.EPISODE_DIR = d
            mem = yaml.safe_load(pilot_runs.build_run_config(
                base, "L1", "/x"))["memory"]
            online = os.path.join(d, "online.sqlite")
            res = run_closed_loop(
                ClosedLoopConfig(seed=2, n_users=4, n_rounds=40,
                                 max_inject=40, run_id="pl-t-m-L1"),
                BatchLoopConfig.from_config(mem),
                mem["static_thresholds"], store=LearnerStore(online))
            with open(os.path.join(d, "pl-t-m-L1.jsonl"), "w") as fh:
                for e in res.events:
                    fh.write(json.dumps(e) + "\n")
            snap = json.dumps(res.store.batch_loop_snapshot(),
                              sort_keys=True)
            res.store.close()
            # An interrupted L2 left a partial log and a dirty sidecar.
            with open(os.path.join(d, "pl-t-m-L2.jsonl"), "w") as fh:
                fh.write(json.dumps(res.events[0]) + "\n")
            side = os.path.join(d, "learner.sqlite")
            shutil.copy(online, side)
            moved = pilot_runs.prepare_resume("L2", "pl-t-m-L2", side, d,
                                              "m", base, "t")
            self.assertTrue(moved and os.path.exists(moved))
            self.assertFalse(os.path.exists(
                os.path.join(d, "pl-t-m-L2.jsonl")))
            store = LearnerStore(side)
            try:
                self.assertEqual(json.dumps(store.batch_loop_snapshot(),
                                            sort_keys=True), snap)
            finally:
                store.close()
        finally:
            e2e_smoke.EPISODE_DIR = old
            shutil.rmtree(d, ignore_errors=True)


class WatchdogTest(unittest.TestCase):

    def test_stalled_harness_is_stopped(self):
        import sys
        import tempfile
        log = tempfile.NamedTemporaryFile("w", suffix=".jsonl",
                                          delete=False)
        log.close()
        out = open(os.devnull, "w")
        try:
            rc, stalled = pilot_runs.run_with_watchdog(
                [sys.executable, "-c", "import time; time.sleep(60)"],
                out, log.name, stall_s=1.0, poll_s=0.5)
            self.assertTrue(stalled)
            rc, stalled = pilot_runs.run_with_watchdog(
                [sys.executable, "-c", "pass"], out, log.name,
                stall_s=30.0, poll_s=0.2)
            self.assertFalse(stalled)
            self.assertEqual(rc, 0)
        finally:
            out.close()
            os.remove(log.name)


class MissingFactsTest(unittest.TestCase):
    """Subtask 16 follow-up: pilot and smoke learner runs run the
    missing-fact judge."""

    def test_pilot_harness_command_runs_the_miss_judge(self):
        from types import SimpleNamespace
        args = SimpleNamespace(
            dataset="pm_v1.json", users=20, interactions=12,
            model="gpt-4o", judge="gpt-5.4:azure", missing_facts="all",
            missing_facts_model="gpt-5.4:azure")
        cmd = pilot_runs.harness_cmd("L1", args, "rid", "out")
        i = cmd.index("--missing-facts")
        self.assertEqual(cmd[i + 1], "all")
        self.assertEqual(cmd[cmd.index("--missing-facts-model") + 1],
                         "gpt-5.4:azure")
        self.assertIn("kernel_shared_learner", cmd)
        args.missing_facts = "off"
        self.assertNotIn("--missing-facts",
                         pilot_runs.harness_cmd("A", args, "rid", "out"))

    def test_smoke_learner_run_always_runs_the_miss_judge(self):
        from scripts import e2e_smoke
        self.assertEqual(e2e_smoke.missing_facts_for("learner", "off"),
                         "all")
        self.assertEqual(e2e_smoke.missing_facts_for("learner",
                                                     "sample:0.3"),
                         "sample:0.3")
        self.assertEqual(e2e_smoke.missing_facts_for("static", "off"), "off")

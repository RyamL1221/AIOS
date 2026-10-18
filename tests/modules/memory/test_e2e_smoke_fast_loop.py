"""Tests for the Subtask-14 fast-loop checks: the episode checker's
``fast_loop`` check and the smoke suite's config switch and
``fast_loop_replay_equal`` check."""
import json
import os
import shutil
import tempfile
import unittest

from aios.memory.learner.fast_loop import FastLoopConfig, replay_events
from aios.memory.learner.sim import SimConfig, simulate
from aios.memory.learner.store import LearnerStore
from scripts import e2e_smoke
from scripts.check_episodes import check_events, check_fast_loop

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                     ".."))


def _events():
    return simulate(SimConfig(seed=4, n_users=2, n_trials=6,
                              similarity_threshold=0.5,
                              novelty_threshold=0.8)).events


class FastLoopCheckTest(unittest.TestCase):

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fl_check_")
        self.events = _events()
        self.sidecar = os.path.join(self.dir, "online.sqlite")
        store = LearnerStore(self.sidecar)
        replay_events(self.events, store)
        store.close()

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def test_passes_when_sidecar_matches_the_log(self):
        ok, detail = check_fast_loop(self.events, self.sidecar)
        self.assertTrue(ok, detail)
        self.assertIn("full snapshot", detail)

    def test_fails_when_a_rewarded_trial_has_no_row(self):
        extra = dict(self.events[-1], event="reward", trial_id="999",
                     missing_facts=[], reward_value=3.0)
        ok, detail = check_fast_loop(self.events + [extra], self.sidecar)
        self.assertFalse(ok)
        self.assertIn("without a trial_stats row", detail)

    def test_fails_when_stats_differ(self):
        # Drop one usage event from the online side.
        online = os.path.join(self.dir, "partial.sqlite")
        store = LearnerStore(online)
        i = next(i for i, e in enumerate(self.events)
                 if e["event"] == "usage")
        replay_events(self.events[:i] + self.events[i + 1:], store)
        store.close()
        ok, detail = check_fast_loop(self.events, online)
        self.assertFalse(ok)
        self.assertIn("online != replay", detail)

    def test_only_trial_rows_compared_when_sidecar_holds_other_runs(self):
        other = simulate(SimConfig(seed=5, run_id="other", n_users=1,
                                   n_trials=3)).events
        store = LearnerStore(self.sidecar)
        replay_events(other, store)
        store.close()
        ok, detail = check_fast_loop(self.events, self.sidecar)
        self.assertTrue(ok, detail)
        self.assertIn("trial rows only", detail)

    def test_check_events_adds_the_check_only_when_asked(self):
        names = [r.name for r in check_events(self.events, "static")
                 .results]
        self.assertNotIn("fast_loop", names)
        report = check_events(self.events, "static",
                              fast_loop_sidecar=self.sidecar)
        self.assertIn("fast_loop", [r.name for r in report.results])


class SmokeFastLoopTest(unittest.TestCase):

    def setUp(self):
        with open(os.path.join(_ROOT, "aios", "config",
                               "config.yaml.example")) as fh:
            self.baseline = fh.read()

    def test_build_mode_config_switches_fast_loop(self):
        import yaml
        for mode in e2e_smoke.MODES:
            on = yaml.safe_load(e2e_smoke.build_mode_config(
                self.baseline, mode, fast_loop=True))["memory"]
            self.assertTrue(FastLoopConfig.from_config(on).enabled)
            same = e2e_smoke.build_mode_config(self.baseline, mode)
            off = yaml.safe_load(same)["memory"]
            # Learner mode needs the fast loop: always on (Subtask 16).
            self.assertEqual(FastLoopConfig.from_config(off).enabled,
                             mode == "learner")

    def test_replay_equal_check(self):
        tmp = tempfile.mkdtemp(prefix="fl_smoke_")
        try:
            events = _events()
            log = os.path.join(tmp, "run.jsonl")
            with open(log, "w") as fh:
                for e in events:
                    fh.write(json.dumps(e) + "\n")
            online = os.path.join(tmp, "online.sqlite")
            store = LearnerStore(online)
            replay_events(events, store)
            store.close()
            ok, detail = e2e_smoke._check_fast_loop_replay(
                log, online, tmp, "t")
            self.assertTrue(ok, detail)
            # An empty online sidecar fails.
            empty = os.path.join(tmp, "empty.sqlite")
            LearnerStore(empty).close()
            ok, detail = e2e_smoke._check_fast_loop_replay(
                log, empty, tmp, "t2")
            self.assertFalse(ok)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

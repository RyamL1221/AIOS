"""Retrieval episode events carry the applied retrieve thresholds
(Subtask 15, DEV_STATUS known issue 21: ``threshold`` was always null)."""
import json
import os
import shutil
import tempfile
import unittest

from aios.memory.context_injector import ContextInjector
from aios.memory.learner.episodes import EpisodeLogger
from tests.modules.memory.test_static_threshold_gate import (
    FakeProvider,
    _make_manager,
    _retrieve_syscall,
)


def _read(path):
    with open(path) as fh:
        return [json.loads(line) for line in fh if line.strip()]


class GateDetailTest(unittest.TestCase):

    def test_static_gate_reports_both_thresholds(self):
        m = _make_manager(FakeProvider(), static_enabled=True)
        m._pairwise_cosine = lambda a, b: 0.0
        results = [
            {"content": "a", "memory_id": "a", "similarity": 0.9},
            {"content": "b", "memory_id": "b", "similarity": 0.2},
        ]
        detail = {}
        kept = m._apply_retrieval_policy(
            results, _retrieve_syscall().query, detail_out=detail)
        self.assertEqual([r["memory_id"] for r in kept], ["a"])
        self.assertAlmostEqual(detail["similarity_threshold"], 0.5)
        self.assertAlmostEqual(detail["redundancy_threshold"], 0.8)


class RetrievalEventTest(unittest.TestCase):

    def _log(self, gate_detail):
        d = tempfile.mkdtemp(prefix="retr_thr_")
        try:
            ci = ContextInjector.__new__(ContextInjector)

            class _MM:
                _latest_llm_core = "qwen2.5:7b"

            ci.memory_manager = _MM()
            ci.memory_manager._episode_logger = EpisodeLogger(directory=d)
            ci._log_retrieval_episode(
                user_id="u", trial_id="0", run_id="r", query=None,
                user_text="q",
                candidates=[{"memory_id": "a", "content": "x",
                             "similarity": 0.7}],
                kept=[{"memory_id": "a"}], gate_detail=gate_detail)
            ci.memory_manager._episode_logger.close()
            return _read(os.path.join(d, "r.jsonl"))[0]
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_gated_event_carries_thresholds(self):
        ev = self._log({"similarity_threshold": 0.56,
                        "redundancy_threshold": 0.7})
        self.assertEqual(ev["threshold"], 0.56)
        self.assertEqual(ev["redundancy_threshold"], 0.7)

    def test_ungated_event_is_null(self):
        ev = self._log(None)
        self.assertIsNone(ev["threshold"])
        self.assertIsNone(ev["redundancy_threshold"])


class CheckerTest(unittest.TestCase):

    def _events(self, thr):
        return [{"event": "retrieval", "run_id": "r", "trial_id": "0",
                 "candidates": [{"id": "a", "score": 0.6}],
                 "kept_ids": ["a"], "threshold": thr,
                 "redundancy_threshold": thr}]

    def test_retrieval_threshold_check(self):
        from scripts.check_episodes import _check_retrieval_threshold
        self.assertTrue(_check_retrieval_threshold(
            self._events(0.5), "static")[0])
        self.assertFalse(_check_retrieval_threshold(
            self._events(None), "static")[0])
        self.assertTrue(_check_retrieval_threshold(
            self._events(None), "none")[0])
        self.assertFalse(_check_retrieval_threshold(
            self._events(0.5), "native")[0])
        # A retrieval with no candidates ran no gate.
        empty = [dict(self._events(None)[0], candidates=[])]
        self.assertTrue(_check_retrieval_threshold(empty, "linucb")[0])


if __name__ == "__main__":
    unittest.main()

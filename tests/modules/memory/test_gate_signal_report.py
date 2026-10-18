"""Tests for ``scripts/gate_signal_report.py`` (Subtask 13)."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", ".."))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts import gate_signal_report as gsr  # noqa: E402


class GateSignalReportTest(unittest.TestCase):
    def test_percentile_interpolates(self):
        values = [0.1, 0.2, 0.3, 0.4, 0.5]
        self.assertAlmostEqual(gsr.percentile(values, 50), 0.3)
        self.assertAlmostEqual(gsr.percentile(values, 25), 0.2)
        self.assertAlmostEqual(gsr.percentile(values, 90), 0.46)
        self.assertEqual(gsr.percentile([0.7], 10), 0.7)
        self.assertIsNone(gsr.percentile([], 50))

    def test_report_reads_candidates_and_gated_writes_only(self):
        events = [
            {"event": "retrieval", "candidates": [
                {"id": "a", "score": 0.2}, {"id": "b", "score": 0.6},
                {"id": "c", "score": None}]},
            {"event": "retrieval", "candidates": []},
            {"event": "write", "memory_type": "conversation",
             "decision": "admit", "max_sim": 0.5},
            {"event": "write", "memory_type": "conversation",
             "decision": "reject", "max_sim": 0.9},
            # Not gated: no max_sim.
            {"event": "write", "memory_type": "profile",
             "decision": "update", "max_sim": None},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "run_x.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(json.dumps(e) for e in events) + "\n")
            report = gsr.report_log(path)
        self.assertEqual(report["run"], "run_x")
        self.assertEqual(report["retrieval_similarity"]["n"], 2)
        self.assertEqual(report["retrieval_similarity"]["p50"], 0.4)
        self.assertEqual(report["novelty_max_sim"]["n"], 2)
        self.assertEqual(report["novelty_max_sim"]["p50"], 0.7)
        self.assertEqual(
            list(report["novelty_max_sim_by_type"]), ["conversation"])


    def test_by_type_nondup_pairwise_and_grids(self):
        events = [
            {"event": "write", "memory_id": "p", "memory_type": "profile",
             "decision": "admit", "max_sim": 0.0, "llm_core": "m"},
            {"event": "write", "memory_id": "c1",
             "memory_type": "conversation", "decision": "admit",
             "max_sim": 0.95},
            {"event": "write", "memory_id": "c2",
             "memory_type": "conversation", "decision": "reject",
             "max_sim": 1.0},          # exact duplicate: excluded
            {"event": "retrieval", "candidates": [
                {"id": "p", "score": 0.46}, {"id": "c1", "score": 0.62}]},
            {"event": "injection", "redundancy_pairwise": [
                {"a_id": "p", "b_id": "c1", "similarity": 0.3},
                {"a_id": "c1", "b_id": "c2", "similarity": 0.9}]},
        ]
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "run_y.jsonl")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("\n".join(json.dumps(e) for e in events) + "\n")
            r = gsr.report_log(path)
        self.assertEqual(r["model"], "m")
        self.assertEqual(r["retrieval_similarity_by_type"]["profile"][
            "p50"], 0.46)
        self.assertEqual(r["novelty_max_sim"]["n"], 3)
        self.assertEqual(r["novelty_max_sim_nondup"]["n"], 2)
        self.assertEqual(r["novelty_max_sim_nondup_by_type"][
            "conversation"]["n"], 1)
        self.assertEqual(r["redundancy_pairwise"]["n"], 2)
        self.assertIn("conversation/profile",
                      r["redundancy_pairwise_by_type"])
        g = gsr.propose_grids(r)
        self.assertEqual(g["similarity_threshold"][0], 0.0)
        self.assertEqual(g["novelty_threshold"][-2:], [0.99, 1.01])
        self.assertEqual(g["redundancy_threshold"][-2:], [0.99, 1.01])
        self.assertEqual(g["similarity_threshold"],
                         sorted(g["similarity_threshold"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)

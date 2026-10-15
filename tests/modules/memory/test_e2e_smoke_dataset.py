"""Tests for the smoke suite on the fixed dataset (Subtask 13): the
harness command replays the dataset, and the ``upsert_single_memory``
check. No kernel, no harness.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_e2e_smoke_dataset.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts import e2e_smoke  # noqa: E402

USER = "u003_ada_smoke_none_x_s0__kernel_shared"


def _write(memory_type, decision, trial_id, user=USER):
    return {"event": "write", "user_id": user, "trial_id": trial_id,
            "memory_type": memory_type, "decision": decision}


class HarnessCommandTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="smoke_dataset_")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _command(self, **kwargs):
        with patch.object(e2e_smoke.subprocess, "run") as run:
            run.return_value.returncode = 0
            e2e_smoke.run_harness(
                "none", "run1", "qwen2.5:7b:ollama", "qwen2.5:7b:ollama",
                os.path.join(self.dir, "h.log"), self.dir, **kwargs)
        return run.call_args.args[0]

    def test_dataset_and_split_are_passed_to_the_harness(self):
        cmd = self._command(dataset="/data/pm_v1.json", split="dev")
        i = cmd.index("--dataset")
        self.assertEqual(cmd[i:i + 4],
                         ["--dataset", "/data/pm_v1.json", "--split", "dev"])

    def test_without_a_dataset_the_harness_generates(self):
        cmd = self._command()
        self.assertNotIn("--dataset", cmd)
        self.assertNotIn("--split", cmd)

    def test_default_is_the_committed_dev_split(self):
        self.assertTrue(e2e_smoke.DEFAULT_DATASET.endswith(os.path.join(
            "Cerebrum", "benchmarks", "shared_memory", "datasets",
            "pm_v1.json")))
        self.assertEqual(e2e_smoke.DEFAULT_SPLIT, "dev")
        self.assertIn("upsert_single_memory", e2e_smoke.CHECK_NAMES)

    def test_missing_dataset_file_stops_the_suite(self):
        rc = e2e_smoke.main(
            ["--modes", "none", "--dataset",
             os.path.join(self.dir, "absent.json")])
        self.assertEqual(rc, 2)


class UpsertCheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="smoke_upsert_")
        self.log = os.path.join(self.dir, "run.jsonl")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _check(self, events, store):
        with open(self.log, "w", encoding="utf-8") as fh:
            for e in events:
                fh.write(json.dumps(e) + "\n")
        return e2e_smoke._check_single_memory_upsert(
            self.log, store_types=lambda user: store)

    GOOD = [
        _write("profile", "admit", "0"),
        _write("task_context", "admit", "0"),
        _write("conversation", "admit", "0"),
        _write("profile", "noop", "1"),
        _write("task_context", "update", "1"),
        _write("conversation", "admit", "1"),
    ]

    def test_passes_on_one_profile_and_one_task_context(self):
        ok, detail = self._check(
            self.GOOD,
            {"profile": 1, "task_context": 1, "conversation": 2})
        self.assertTrue(ok, detail)
        self.assertIn("admit=2", detail)
        self.assertIn("noop=1", detail)
        self.assertIn("update=1", detail)

    def test_fails_when_a_second_profile_is_created(self):
        """What every run did while the upsert was broken."""
        events = [
            _write("profile", "admit", "0"),
            _write("task_context", "admit", "0"),
            _write("profile", "admit", "1"),
            _write("task_context", "admit", "1"),
        ]
        ok, detail = self._check(
            events, {"profile": 2, "task_context": 2})
        self.assertFalse(ok)
        self.assertIn("already stored", detail)
        self.assertIn("2 profile memories", detail)

    def test_fails_on_a_rejected_recreate(self):
        """A gated mode rejecting the re-created duplicate is still a
        broken upsert, even though the store holds one profile."""
        events = self.GOOD[:3] + [_write("profile", "reject", "1")]
        ok, detail = self._check(
            events, {"profile": 1, "task_context": 1})
        self.assertFalse(ok)
        self.assertIn("'reject'", detail)

    def test_a_rejected_first_write_may_be_created_later(self):
        events = [
            _write("profile", "admit", "0"),
            _write("task_context", "reject", "0"),
            _write("task_context", "admit", "1"),
            _write("task_context", "update", "2"),
        ]
        ok, detail = self._check(
            events, {"profile": 1, "task_context": 1})
        self.assertTrue(ok, detail)

    def test_fails_on_duplicates_in_the_store_alone(self):
        ok, detail = self._check(
            self.GOOD, {"profile": 1, "task_context": 3})
        self.assertFalse(ok)
        self.assertIn("3 task_context memories", detail)

    def test_fails_when_no_store_is_readable_or_no_writes(self):
        ok, detail = self._check(self.GOOD, None)
        self.assertFalse(ok)
        self.assertIn("could be read", detail)
        ok, detail = self._check([], {"profile": 1})
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main(verbosity=2)

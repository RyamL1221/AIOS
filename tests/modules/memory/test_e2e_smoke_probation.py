"""Tests for the smoke suite's write-tier checks (Subtask 12): the
scratch-sidecar / probation-band config edits, the ``shadow_store``
check and the ``probation_accounting`` check. No kernel, no harness.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_e2e_smoke_probation.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

import yaml  # noqa: E402

from aios.memory.learner.store import LearnerStore  # noqa: E402
from scripts import e2e_smoke  # noqa: E402

_EXAMPLE = os.path.join(_REPO_ROOT, "aios", "config", "config.yaml.example")


class ConfigEditTest(unittest.TestCase):
    def setUp(self):
        with open(_EXAMPLE, encoding="utf-8") as fh:
            self.baseline = fh.read()

    def test_sidecar_and_band_are_set_and_nothing_else_changes(self):
        path = "/tmp/dir with space/gl.sqlite"
        plain = e2e_smoke.build_mode_config(self.baseline, "static")
        cfg = e2e_smoke.build_mode_config(
            self.baseline, "static", sidecar_path=path, probation_band=0.4)
        memory = yaml.safe_load(cfg)["memory"]
        self.assertEqual(memory["gate_learner"]["sidecar_path"], path)
        self.assertEqual(memory["write_tiers"]["probation_band"], 0.4)
        changed = [
            (a, b) for a, b in zip(plain.splitlines(), cfg.splitlines())
            if a != b]
        self.assertEqual(len(changed), 2)
        self.assertEqual(len(plain.splitlines()), len(cfg.splitlines()))

    def test_probation_pass_pins_the_novelty_threshold(self):
        from aios.memory.static_thresholds import resolve_threshold
        cfg = e2e_smoke.build_mode_config(
            self.baseline, "static", probation_band=0.4,
            novelty_threshold=e2e_smoke.PROBATION_NOVELTY)
        st = yaml.safe_load(cfg)["memory"]["static_thresholds"]
        self.assertEqual(st["novelty_threshold"]["overrides"], [])
        self.assertEqual(
            resolve_threshold(st["novelty_threshold"], "qwen2.5:7b",
                              "conversation"), 0.6)
        # The other gates keep the tuned per-model values.
        self.assertTrue(st["similarity_threshold"]["overrides"])

    def test_defaults_leave_the_band_off(self):
        cfg = e2e_smoke.build_mode_config(self.baseline, "static")
        memory = yaml.safe_load(cfg)["memory"]
        self.assertEqual(memory["write_tiers"]["probation_band"], 0.0)
        self.assertTrue(e2e_smoke._shadow_setting(cfg))

    def test_checks_are_reported(self):
        for name in ("shadow_store", "probation_accounting"):
            self.assertIn(name, e2e_smoke.CHECK_NAMES)


class SidecarCheckTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="smoke_tiers_")
        self.sidecar = os.path.join(self.dir, "gl.sqlite")
        self.log = os.path.join(self.dir, "run.jsonl")
        self.store = LearnerStore(self.sidecar)

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _write_log(self, events):
        with open(self.log, "w", encoding="utf-8") as fh:
            for e in events:
                fh.write(json.dumps(e) + "\n")

    @staticmethod
    def _reject(shadow_id, text="t"):
        return {"event": "write", "decision": "reject", "max_sim": 0.9,
                "trial_id": "1", "shadow_id": shadow_id, "memory_text": text}

    @staticmethod
    def _probation(memory_id):
        return {"event": "write", "decision": "admit", "tier": "probation",
                "memory_id": memory_id}

    # --- shadow_store ---
    def test_shadow_store_passes_when_every_reject_has_its_row(self):
        self.store.add_shadow("s1", user_id="u", text="t")
        self._write_log([self._reject("s1")])
        ok, detail = e2e_smoke._check_shadow_store(
            self.log, self.sidecar, True)
        self.assertTrue(ok, detail)

    def test_shadow_store_fails_on_missing_or_mismatched_row(self):
        self._write_log([self._reject("s1")])
        self.assertFalse(e2e_smoke._check_shadow_store(
            self.log, self.sidecar, True)[0])
        self.store.add_shadow("s1", user_id="u", text="different")
        self.assertFalse(e2e_smoke._check_shadow_store(
            self.log, self.sidecar, True)[0])
        self.assertFalse(e2e_smoke._check_shadow_store(
            self.log, os.path.join(self.dir, "absent.sqlite"), True)[0])

    def test_shadow_store_trivial_cases(self):
        self._write_log([self._reject("s1")])
        self.assertTrue(e2e_smoke._check_shadow_store(
            self.log, self.sidecar, False)[0])           # shadow off
        self._write_log([{"event": "write", "decision": "admit"}])
        self.assertTrue(e2e_smoke._check_shadow_store(
            self.log, self.sidecar, True)[0])            # no rejects

    # --- probation_accounting ---
    def test_every_probation_memory_accounted_for(self):
        for mid in ("p1", "p2", "p3"):
            self.store.register_probation(mid, user_id="u")
        self.store.set_memory_tier("p1", "active")
        self.store.set_memory_tier("p2", "expired")
        self.store.add_shadow("s2", user_id="u", text="t",
                              reason="probation_expired")
        self._write_log([
            self._probation("p1"), self._probation("p2"),
            self._probation("p3"),
            {"event": "tier", "memory_id": "p1", "action": "promote"},
            {"event": "tier", "memory_id": "p2", "action": "expire",
             "shadow_id": "s2"},
        ])
        ok, detail = e2e_smoke._check_probation_accounting(
            self.log, self.sidecar)
        self.assertTrue(ok, detail)
        self.assertIn("1 promoted, 1 still on probation, 1 expired", detail)

    def test_fails_when_nothing_went_to_probation(self):
        self._write_log([{"event": "write", "decision": "admit",
                          "tier": "active", "memory_id": "a"}])
        ok, detail = e2e_smoke._check_probation_accounting(
            self.log, self.sidecar)
        self.assertFalse(ok)
        self.assertIn("no write was admitted on probation", detail)

    def test_fails_on_untracked_or_inconsistent_memory(self):
        # Not in the sidecar at all.
        self._write_log([self._probation("p1")])
        self.assertFalse(e2e_smoke._check_probation_accounting(
            self.log, self.sidecar)[0])
        # Sidecar says promoted, but no promote event.
        self.store.register_probation("p1", user_id="u")
        self.store.set_memory_tier("p1", "active")
        self.assertFalse(e2e_smoke._check_probation_accounting(
            self.log, self.sidecar)[0])
        # Expired without a probation_expired shadow row.
        self.store.set_memory_tier("p1", "expired")
        self._write_log([self._probation("p1"),
                         {"event": "tier", "memory_id": "p1",
                          "action": "expire", "shadow_id": "nope"}])
        self.assertFalse(e2e_smoke._check_probation_accounting(
            self.log, self.sidecar)[0])
        # A tier event for a memory that was never on probation.
        self.store.register_probation("p2", user_id="u")
        self._write_log([self._probation("p2"),
                         {"event": "tier", "memory_id": "zz",
                          "action": "promote"}])
        self.assertFalse(e2e_smoke._check_probation_accounting(
            self.log, self.sidecar)[0])


if __name__ == "__main__":
    unittest.main(verbosity=2)

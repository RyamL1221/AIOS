"""Gate-log consumer regression pins (Subtask 6 follow-up).

Several diagnostic scripts grep the kernel gate log lines by exact text.
The refactor initially dropped the "static " prefix and the "STATIC"
reject label (fixed in fix(memory): restore pre-refactor gate log
output). This test pins the exact substrings those consumers depend on
against the gate-policy golden LOG sequence, so a future refactor that
changes the wording again fails here (not silently in a downstream
script).

Consumers pinned (see docs/GATE_POLICY_INTERFACE.md "Follow-up"):
- scripts/verify_retrieve_threshold_causal.py → "static retrieve gate:
  similarity_threshold"
- scripts/verify_novelty_threshold_causal.py → "STATIC novelty gate
  REJECTED", "static novelty gate:"
- scripts/characterize_maxsim_vs_threshold.py → "static novelty gate:"
- adaptive report_reward summary → "bandits=[" field

The AIOS/Cerebrum injection-line parsers key on the ContextInjector
"Injected N memories ..." line, which the refactor did not modify, so
they are covered by their own suites and not re-pinned here.
"""
from __future__ import annotations

import json
import os
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_GOLDEN = os.path.join(_HERE, "_golden", "gate_policy_golden.json")


class GateLogConsumerPins(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(_GOLDEN) as f:
            data = json.load(f)
        cls.logs = {m["mode"]: m.get("logs", []) for m in data}

    def _has(self, mode: str, needle: str) -> bool:
        return any(needle in r["message"] for r in self.logs[mode])

    def test_static_retrieve_gate_prefix_present(self):
        # verify_retrieve_threshold_causal.py depends on this exact text.
        self.assertTrue(
            self._has("static_on",
                      "static retrieve gate: similarity_threshold"),
            "static retrieve-gate similarity line lost its 'static ' "
            "prefix (breaks verify_retrieve_threshold_causal.py)",
        )
        self.assertTrue(
            self._has("static_on",
                      "static retrieve gate: redundancy_threshold"),
            "static retrieve-gate redundancy line lost its 'static ' "
            "prefix",
        )

    def test_static_novelty_gate_line_present(self):
        # characterize_maxsim_vs_threshold.py + verify_novelty_* rely on
        # the static novelty decision line existing.
        self.assertTrue(
            self._has("static_on", "static novelty gate:"),
            "static novelty gate decision line was dropped",
        )

    def test_static_reject_label_present(self):
        # verify_novelty_threshold_causal.py greps "STATIC novelty gate
        # REJECTED".
        self.assertTrue(
            self._has("static_on", "STATIC novelty gate REJECTED"),
            "static reject line lost its 'STATIC' label",
        )

    def test_static_has_no_converged_arm_wording(self):
        # The adaptive "honoring converged arm" wording must NOT appear
        # on the static path (static has no bootstrap fail-open).
        self.assertFalse(
            self._has("static_on", "honoring converged arm"),
            "adaptive wipeout wording bled into the static path",
        )

    def test_adaptive_report_reward_has_bandits_field(self):
        # The report_reward summary line's bandits=[...] field is read by
        # log-scraping analyses.
        self.assertTrue(
            self._has("adaptive_on", "bandits=["),
            "report_reward summary lost its bandits=[...] field",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

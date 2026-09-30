"""Gate-policy golden-equivalence test (Subtask 6).

Subtask 6 refactors the scattered gate logic into a pluggable
``GatePolicy`` interface. It is a PURE REFACTOR: gate decisions, kept
ids, LinUCB A/b state + per-arm update counts, and
``policy_trials.jsonl`` records (apart from ts/run_id) must be
byte-identical in every mode.

``_golden/gate_policy_golden.json`` was captured from the PRE-REFACTOR
commit via ``gen_gate_policy_golden.py``. This test replays the SAME
harness against the CURRENT code and asserts an exact match across all
four modes (both_off, static_on, adaptive_on, native).

Regenerate the golden ONLY when a behavior change is intended and
approved (there is none in Subtask 6): check out the pre-refactor gate
code and run ``gen_gate_policy_golden.py``.

Run standalone:
    .venv/bin/python -m pytest \
        tests/modules/memory/test_gate_policy_golden_equivalence.py -q
"""
from __future__ import annotations

import json
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _gate_policy_golden_harness as h  # noqa: E402

_GOLDEN_PATH = os.path.join(_HERE, "_golden", "gate_policy_golden.json")


def _canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, default=str)


class GatePolicyGoldenEquivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(_GOLDEN_PATH) as f:
            cls.golden = json.load(f)
        cls.golden_by_mode = {m["mode"]: m for m in cls.golden}

    def test_all_four_modes_present(self):
        self.assertEqual(
            sorted(self.golden_by_mode),
            ["adaptive_on", "both_off", "native", "static_on"],
        )

    def test_current_matches_golden_per_mode(self):
        current = {m["mode"]: m for m in h.run_all()}
        for mode, golden in self.golden_by_mode.items():
            cur = current[mode]
            # Steps (gate decisions + kept ids) must match exactly.
            self.assertEqual(
                _canonical(cur["steps"]),
                _canonical(golden["steps"]),
                f"gate decisions / kept ids differ for mode={mode}",
            )
            # Bandit A/b + update counts must match exactly.
            self.assertEqual(
                _canonical(cur["bandit_state"]),
                _canonical(golden["bandit_state"]),
                f"LinUCB bandit state differs for mode={mode}",
            )
            # policy_trials.jsonl records (ts/run_id normalized).
            self.assertEqual(
                _canonical(cur["trial_records"]),
                _canonical(golden["trial_records"]),
                f"policy_trials records differ for mode={mode}",
            )
            # Log output (level + logger + scrubbed message per record).
            # Subtask 6 follow-up: guards against future refactors
            # silently changing gate log lines (the static prefix, the
            # "honoring converged arm" wording, dropped trace lines).
            self.assertEqual(
                _canonical(cur.get("logs")),
                _canonical(golden.get("logs")),
                f"log output differs for mode={mode}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)

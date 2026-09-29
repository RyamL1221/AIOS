"""Deterministic golden-output equivalence test for ContextInjector
(Subtask 2 follow-up).

A live same-seed pilot is not deterministic at temperature 1.0, so this
replaces it with a GOLDEN fixture: `_golden/injector_golden.json` holds
the exact `inject()` output (final messages, injected_count,
source_agents, memory_types) produced by the PRE-CHANGE
`context_injector.py` (commit 7d65fd3), across fixed candidate-memory
fixtures × each gating flag state. This test runs the SAME harness
against the CURRENT code and asserts byte-identical output — proving the
Subtask-2 changes (`after_gate` trace stage + fixed-filter WARNING
tripwire) did not alter injected content or gate decisions.

Regenerate the golden (only when a behavior change is intended and
approved) by checking out the reference `context_injector.py` and
running `gen_injector_golden.py`.

Run standalone:
    .venv/bin/python -m pytest tests/modules/memory/test_injector_golden_equivalence.py -q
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

import _injector_golden_harness as h  # noqa: E402

_GOLDEN_PATH = os.path.join(_HERE, "_golden", "injector_golden.json")


def _canonical(case: dict) -> dict:
    """Normalize a case dict for comparison (JSON round-trip so tuples/
    types match the loaded golden exactly)."""
    return json.loads(json.dumps(case, sort_keys=True, default=str))


class InjectorGoldenEquivalence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(_GOLDEN_PATH) as f:
            cls.golden = json.load(f)
        cls.golden_by_key = {
            (c["fixture"], c["flag_state"]): c for c in cls.golden
        }

    def test_golden_covers_all_cases(self):
        # 5 fixtures x 3 flag states = 15 cases.
        self.assertEqual(len(self.golden), 15)
        self.assertEqual(
            len({(c["fixture"], c["flag_state"]) for c in self.golden}),
            15,
        )

    def test_current_matches_golden(self):
        current = h.run_all()
        self.assertEqual(
            len(current), len(self.golden),
            "case count changed vs golden",
        )
        mismatches = []
        for case in current:
            key = (case["fixture"], case["flag_state"])
            golden = self.golden_by_key.get(key)
            self.assertIsNotNone(
                golden, f"no golden for {key}"
            )
            if _canonical(case) != _canonical(golden):
                mismatches.append(key)
        self.assertFalse(
            mismatches,
            "inject() output differs from the 7d65fd3 golden for "
            f"cases: {mismatches} — the Subtask-2 changes must not alter "
            "injected content or gate decisions.",
        )

    def test_messages_and_injected_count_identical_per_case(self):
        # Explicit per-field assertions for a clear failure message.
        current_by_key = {
            (c["fixture"], c["flag_state"]): c for c in h.run_all()
        }
        for key, golden in self.golden_by_key.items():
            cur = current_by_key[key]
            self.assertEqual(
                cur["messages"], golden["messages"],
                f"final messages differ for {key}",
            )
            self.assertEqual(
                cur["injected_count"], golden["injected_count"],
                f"injected_count differs for {key}",
            )
            self.assertEqual(
                cur["source_agents"], golden["source_agents"],
                f"source_agents differ for {key}",
            )
            self.assertEqual(
                cur["memory_types"], golden["memory_types"],
                f"memory_types differ for {key}",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Generate the gate-policy golden fixture (Subtask 6).

Run this against the PRE-REFACTOR code to capture the equivalence
oracle, then again is NOT needed — the equivalence test replays the
same harness against the refactored code and asserts a byte-identical
match.

Usage (from repo root):
    .venv/bin/python tests/modules/memory/gen_gate_policy_golden.py

Writes ``_golden/gate_policy_golden.json``.
"""
from __future__ import annotations

import json
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import _gate_policy_golden_harness as h  # noqa: E402

_GOLDEN_DIR = os.path.join(_HERE, "_golden")
_GOLDEN_PATH = os.path.join(_GOLDEN_DIR, "gate_policy_golden.json")


def main() -> None:
    os.makedirs(_GOLDEN_DIR, exist_ok=True)
    out = h.run_all()
    with open(_GOLDEN_PATH, "w") as f:
        json.dump(out, f, indent=2, sort_keys=True, default=str)
    print(f"wrote {_GOLDEN_PATH} ({len(out)} modes)")


if __name__ == "__main__":
    main()

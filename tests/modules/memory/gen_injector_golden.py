"""Generate the injector golden fixture.

Runs the shared harness (`_injector_golden_harness.run_all`) against
whatever `aios/memory/context_injector.py` is currently on disk and
writes the canonical output to `_golden/injector_golden.json`.

To capture the PRE-CHANGE baseline, this is run with the 7d65fd3 version
of `context_injector.py` swapped in (see the generation procedure in
docs/GATE_ROUTING_VERIFICATION.md → Follow-up). The equivalence test
then runs the same harness against the CURRENT code and asserts equality.

Usage:
    .venv/bin/python tests/modules/memory/gen_injector_golden.py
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

import _injector_golden_harness as h  # noqa: E402


def main():
    out_dir = os.path.join(_HERE, "_golden")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "injector_golden.json")
    cases = h.run_all()
    with open(out_path, "w") as f:
        json.dump(cases, f, indent=2, sort_keys=True, default=str)
    print(f"wrote {len(cases)} cases to {out_path}")


if __name__ == "__main__":
    main()

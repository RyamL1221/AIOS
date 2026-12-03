"""Every driver runs its kernel trials in kernel sessions unless
``KERNEL_SESSIONS=off`` (Subtask 20b, G6; docs/FULL_GRID.md): each
harness call passes ``--kernel-sessions "$KERNEL_SESSIONS"``, which
defaults to on."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DRIVERS = sorted(p for p in (ROOT / "scripts").glob("run_*.sh")
                 if "run_evaluation" in p.read_text())


def test_there_are_drivers():
    assert len(DRIVERS) >= 10


@pytest.mark.parametrize("driver", DRIVERS, ids=lambda p: p.name)
def test_every_harness_call_passes_the_sessions_switch(driver):
    text = driver.read_text()
    lines = text.splitlines()
    # One assignment, the default; nothing sets it again.
    assigned = [line for line in lines
                if not line.lstrip().startswith("#")
                and re.search(r"\bKERNEL_SESSIONS=", line)]
    assert assigned == ['KERNEL_SESSIONS="${KERNEL_SESSIONS:-on}"']
    calls = [n for n, line in enumerate(lines)
             if not line.lstrip().startswith("#")
             and re.search(r"run_evaluation", line)]
    assert calls
    for n in calls:
        command = []
        for line in lines[n:]:
            command.append(line)
            if not line.rstrip().endswith("\\"):
                break
        assert '--kernel-sessions "$KERNEL_SESSIONS"' in "\n".join(command)

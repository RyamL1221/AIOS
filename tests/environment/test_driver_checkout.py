"""Every driver names its own checkout to the harness (Subtask 20d).

The harness imports the kernel's ``aios`` package from its venv (an
editable install of an AIOS checkout) for the scorer's matcher and the
replicated agents' pipeline. A driver starts the kernel from its own
checkout and exports that checkout as ``AIOS_ROOT``; the harness refuses
to run when the package it imports is another checkout's (Cerebrum
``cerebrum/utils/aios_checkout.py``), so one run never scores one
checkout's kernel with another's library. Before Subtask 20d the
variable selected the library by path, and three drivers that ran only
kernel cells did not set it.
"""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DRIVERS = sorted(p for p in (ROOT / "scripts").glob("run_*.sh")
                 if "-m benchmarks.shared_memory.run_evaluation"
                 in p.read_text())
EXPORT = 'export AIOS_ROOT="$AIOS"'


def test_there_are_drivers():
    assert len(DRIVERS) >= 11


@pytest.mark.parametrize("driver", DRIVERS, ids=lambda p: p.name)
def test_the_checkout_is_the_drivers_own_directory(driver):
    lines = [line for line in driver.read_text().splitlines()
             if not line.lstrip().startswith("#")]
    assert 'AIOS="$(pwd)"' in lines
    assert 'CEREBRUM="$AIOS/../Cerebrum"' in lines
    # No driver names a checkout by an absolute path.
    assert not [line for line in lines if re.search(
        r"/Users/|Mobile Documents|~/dev/|\$HOME/dev", line)]


@pytest.mark.parametrize("driver", DRIVERS, ids=lambda p: p.name)
def test_every_harness_call_runs_under_the_drivers_checkout(driver):
    lines = driver.read_text().splitlines()
    calls = [n for n, line in enumerate(lines)
             if not line.lstrip().startswith("#")
             and "-m benchmarks.shared_memory.run_evaluation" in line]
    assert calls
    for n in calls:
        # The subshell the call runs in: back to its opening parenthesis.
        start = next(m for m in range(n, -1, -1)
                     if lines[m].lstrip().startswith("("))
        assert n - start <= 12, "no subshell opens near the call"
        subshell = [line.strip().lstrip("(") for line in lines[start:n]]
        assert EXPORT in subshell, f"line {n + 1}: {EXPORT} not set"
    # And nothing points the harness at another checkout.
    assert set(re.findall(r"AIOS_ROOT=\S+", driver.read_text())) == \
        {'AIOS_ROOT="$AIOS"'}

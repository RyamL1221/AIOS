"""Every driver names its own checkout to the harness (Subtask 20d).

The harness imports the kernel's ``aios`` package from its venv (an
editable install of an AIOS checkout) for the scorer's matcher and the
replicated agents' pipeline. A driver exports the directory it runs
from (where it starts its kernel) as ``AIOS_ROOT``, and the harness
refuses to run when the package it imports is another checkout's
(Cerebrum ``cerebrum/utils/aios_checkout.py``): the library the harness
imports is the driver's directory's. That is not a guarantee about the
kernel that answers: seven of the drivers do not check that port 8000
is free, and accept a kernel already listening there. Before Subtask
20d the variable selected the library by path, and three drivers that
ran no replicated cell did not set it.

Pinned here: the export sits on the code line just above the harness
call's ``cd "$CEREBRUM" && .venv/bin/python``, inside the same subshell,
with ``$AIOS`` assigned once, to the directory the driver runs from.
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
    code = [(m, line.strip().lstrip("(").strip())
            for m, line in enumerate(lines)
            if line.strip() and not line.lstrip().startswith("#")]
    # Every way bash can set AIOS: an assignment (also after export,
    # local, declare or a ; or &&, or with +=), and read.
    sets = [text for _, text in code if re.search(
        r"(^|[\s;&|(])((export|local|declare|readonly)(\s+-\w+)*\s+)?"
        r"AIOS\+?=", text) or re.search(r"\bread\b[^#]*\bAIOS\b(?!_)",
                                         text)]
    assert sets == ['AIOS="$(pwd)"'], sets
    for n in calls:
        # The subshell the call runs in: back to its opening parenthesis.
        start = next(m for m in range(n, -1, -1)
                     if lines[m].lstrip().startswith("("))
        assert n - start <= 12, "no subshell opens near the call"
        before = [text for m, text in code if start <= m < n]
        assert before[-2:] == [EXPORT,
                               'cd "$CEREBRUM" && .venv/bin/python \\'], \
            f"line {n + 1}: {before[-2:]}"
        assert not [text for text in before
                    if "AIOS_ROOT" in text and text != EXPORT]
    # And nothing points the harness at another checkout.
    assert set(re.findall(r"AIOS_ROOT=\S+", driver.read_text())) == \
        {'AIOS_ROOT="$AIOS"'}

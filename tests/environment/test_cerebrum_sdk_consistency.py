"""Guard against a stale installed Cerebrum SDK (Subtask 5).

The Cerebrum SDK is installed from the sibling ``../Cerebrum`` checkout
with a PLAIN (non-editable) install:

    pip install ../Cerebrum --no-deps --force-reinstall

A plain install COPIES the package into ``site-packages`` instead of
linking it, because the hatchling editable install fails on this repo
(the iCloud path contains spaces, and a leftover empty ``cerebrum/`` stub
dir shadows the ``.pth``). The consequence is that editing the local
checkout does NOT update the installed package — the two silently drift,
and the kernel keeps running the old copy. This has already bitten us
(Subtask 4), so this test fails LOUDLY whenever the installed copy no
longer matches the checkout.

Comparison contract:
- For every ``*.py`` file that is actually INSTALLED, the checkout must
  contain an identical-content counterpart at the same relative path.
- We only check the installed subset (the packaged files). The checkout
  legitimately contains many extra files (``example/`` agents, dev
  scripts) that are excluded from the wheel — those are NOT drift.
- iCloud sync duplicates (``foo 2.py``) and ``__pycache__`` are ignored;
  they are filesystem artifacts, not SDK content.

Skips (with a stated reason) when the checkout is not present, so CI and
machines without the sibling repo are unaffected.
"""
from __future__ import annotations

import hashlib
import os
import re

import pytest

# iCloud Drive duplicates a file "foo.py" as "foo 2.py" when it resolves a
# sync conflict; these are not real SDK files.
_ICLOUD_DUP = re.compile(r" \d+\.py$")

# Candidate locations for the local Cerebrum checkout, in priority order.
_CHECKOUT_CANDIDATES = [
    os.path.abspath(
        os.path.join(os.path.dirname(__file__), "..", "..", "..", "Cerebrum")
    ),
]

_REINSTALL_HINT = (
    "The installed Cerebrum SDK has DRIFTED from the local checkout. "
    "The install is a plain (non-editable) copy, so checkout edits do not "
    "propagate automatically. Reinstall with:\n\n"
    "    pip install ../Cerebrum --no-deps --force-reinstall\n\n"
    "(run from the AIOS repo root)."
)


def _installed_cerebrum_dir() -> str | None:
    """Return the installed ``cerebrum`` package directory, or None."""
    try:
        import cerebrum
    except Exception:
        return None
    paths = list(getattr(cerebrum, "__path__", []) or [])
    for p in paths:
        if os.path.isdir(p):
            return p
    return None


def _checkout_cerebrum_dir() -> str | None:
    """Return the local ``../Cerebrum/cerebrum`` package dir, or None."""
    for base in _CHECKOUT_CANDIDATES:
        cand = os.path.join(base, "cerebrum")
        if os.path.isdir(cand):
            return cand
    return None


def _sha256(path: str) -> str:
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read()).hexdigest()


def _iter_installed_py(root: str):
    """Yield (relpath, abspath) for installed .py files worth comparing."""
    for dirpath, _dirs, files in os.walk(root):
        if "__pycache__" in dirpath:
            continue
        for name in files:
            if not name.endswith(".py"):
                continue
            if _ICLOUD_DUP.search(name):
                continue
            abspath = os.path.join(dirpath, name)
            rel = os.path.relpath(abspath, root)
            yield rel, abspath


def test_installed_cerebrum_matches_checkout():
    """Every installed cerebrum .py must match the checkout counterpart."""
    installed = _installed_cerebrum_dir()
    if installed is None:
        pytest.skip("cerebrum SDK is not importable in this environment")

    checkout = _checkout_cerebrum_dir()
    if checkout is None:
        pytest.skip(
            "local Cerebrum checkout not found at ../Cerebrum; "
            "cannot compare installed SDK against source"
        )

    missing_in_checkout = []
    content_diffs = []
    checked = 0

    for rel, abspath in _iter_installed_py(installed):
        checkout_file = os.path.join(checkout, rel)
        if not os.path.exists(checkout_file):
            missing_in_checkout.append(rel)
            continue
        checked += 1
        if _sha256(abspath) != _sha256(checkout_file):
            content_diffs.append(rel)

    # Sanity: if nothing was comparable, the layout assumption is wrong;
    # fail rather than pass vacuously.
    assert checked > 0, (
        "No installed cerebrum .py files were comparable to the checkout; "
        f"installed={installed} checkout={checkout}. "
        + _REINSTALL_HINT
    )

    problems = []
    if content_diffs:
        problems.append(
            "content differs for "
            f"{len(content_diffs)} file(s): {sorted(content_diffs)[:10]}"
        )
    if missing_in_checkout:
        problems.append(
            "installed file(s) absent from checkout: "
            f"{sorted(missing_in_checkout)[:10]}"
        )

    assert not problems, "; ".join(problems) + "\n\n" + _REINSTALL_HINT

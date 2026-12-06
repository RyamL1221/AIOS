#!/usr/bin/env bash
# Build the AIOS and Cerebrum venvs from their locks (docs/CI.md).
#
#   bash scripts/ci/setup_venvs.sh [aios|cerebrum|both]
#
# The checkouts are siblings ($AIOS and $CEREBRUM, by default
# ../Cerebrum), as on the development machine (DEV_STATUS rule 4):
# - AIOS/.venv: requirements-lock.txt with --no-deps, then the Cerebrum
#   checkout as a plain install (the SDK copy).
# - Cerebrum/.venv: its requirements-lock.txt with --no-deps, then the
#   Cerebrum and AIOS checkouts as editable installs.
# On Linux, torch comes from PyTorch's CPU index at the locked version
# (the PyPI wheel needs the CUDA packages, which the locks, frozen on
# macOS, do not hold). A venv whose lock is unchanged since it was built
# (.venv/.lock-sha256, as when CI restores it from its cache) keeps its
# packages; the checkouts are reinstalled every time. A venv it did not
# build (no marker: the development machine's) is replaced only with
# SETUP_VENVS_REBUILD=1.
#
# Environment: PYTHON (default python3.11), CEREBRUM.
set -euo pipefail
export PIP_DISABLE_PIP_VERSION_CHECK=1

AIOS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
CEREBRUM="${CEREBRUM:-$(dirname "$AIOS")/Cerebrum}"
PYTHON="${PYTHON:-python3.11}"
TORCH_INDEX="https://download.pytorch.org/whl/cpu"
WHICH="${1:-both}"

sha() {
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum "$1" | cut -d' ' -f1
    else
        shasum -a 256 "$1" | cut -d' ' -f1
    fi
}

packages() {  # $1 = repo: install its lock into $1/.venv unless current
    local repo=$1 venv="$1/.venv" lock="$1/requirements-lock.txt"
    local want; want=$(sha "$lock")
    if [ -x "$venv/bin/python" ] && [ -f "$venv/.lock-sha256" ] \
        && [ "$(cat "$venv/.lock-sha256")" = "$want" ]; then
        echo "setup_venvs: $venv matches its lock"
        return 0
    fi
    # A venv this script did not build (no marker) is a developer's:
    # never delete it unless asked.
    if [ -e "$venv" ] && [ ! -f "$venv/.lock-sha256" ] \
        && [ "${SETUP_VENVS_REBUILD:-}" != 1 ]; then
        echo "setup_venvs: $venv was not built by this script; set" \
             "SETUP_VENVS_REBUILD=1 to replace it" >&2
        exit 1
    fi
    rm -rf "$venv"
    "$PYTHON" -m venv "$venv"
    local py="$venv/bin/python"
    "$py" -m pip install -q --upgrade \
        "$(grep -E '^pip==' "$lock")"
    local rest; rest=$(mktemp)
    if [ "$(uname -s)" = Linux ]; then
        grep -vE '^torch==' "$lock" > "$rest"
        "$py" -m pip install -q --no-deps -r "$rest"
        "$py" -m pip install -q --no-deps --index-url "$TORCH_INDEX" \
            "$(grep -E '^torch==' "$lock")"
    else
        "$py" -m pip install -q --no-deps -r "$lock"
    fi
    rm -f "$rest"
    echo "$want" > "$venv/.lock-sha256"
    echo "setup_venvs: built $venv"
}

if [ "$WHICH" = aios ] || [ "$WHICH" = both ]; then
    packages "$AIOS"
    "$AIOS/.venv/bin/python" -m pip install -q --no-deps \
        --force-reinstall "$CEREBRUM"
fi
if [ "$WHICH" = cerebrum ] || [ "$WHICH" = both ]; then
    packages "$CEREBRUM"
    # The checkout itself and the AIOS kernel, both editable (the lock
    # leaves both out: tests/agents/test_requirements_lock.py).
    "$CEREBRUM/.venv/bin/python" -m pip install -q --no-deps -e "$CEREBRUM"
    "$CEREBRUM/.venv/bin/python" -m pip install -q --no-deps \
        --no-build-isolation -e "$AIOS"
fi

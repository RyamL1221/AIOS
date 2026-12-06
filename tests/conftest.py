import os

# LiteLLM loads the checkout's .env into the environment when it is
# imported in DEV mode, its default (litellm 1.83.0, ``__init__.py``,
# lines 19-20), so every test process held the Azure key and the Neo4j
# password whatever its caller removed (known issue 51). Set before
# anything imports LiteLLM. A test that needs a value of .env reads it
# itself (``_graphiti_script.load_env``: ``NEO4J_*`` only).
os.environ["LITELLM_MODE"] = "PRODUCTION"

# A kernel built without ``memory.tombstones_path`` keeps its tombstones
# in ``$AIOS_STATE_DIR`` (Subtask 20b, G17): the suite's go to a
# directory of its own, never the user's ``~/.aios_state``. Set here for
# imports, and per test below, so no two tests share a tombstone file.
import tempfile  # noqa: E402

import pytest  # noqa: E402

os.environ["AIOS_STATE_DIR"] = tempfile.mkdtemp(prefix="aios_state_test_")


@pytest.fixture(autouse=True)
def _state_dir_of_its_own(tmp_path_factory, monkeypatch):
    monkeypatch.setenv(
        "AIOS_STATE_DIR", str(tmp_path_factory.mktemp("aios_state"))
    )

# CI's --backend selection and network guard (docs/CI.md).
pytest_plugins = ["tests.ci.pytest_plugin"]

# Test reports carry no key value (Subtask 17, Decision 3): the hook
# redacts every report before the terminal or a JUnit XML prints it.
from aios.utils.pytest_redact import (  # noqa: F401,E402
    pytest_make_collect_report,
    pytest_runtest_makereport,
)


def pytest_ignore_collect(collection_path, config):
    """Leave out a Python file whose name is not a module name (Subtask
    17): iCloud's conflict copies, such as ``test_x 2.py``, beside the
    real file. Collected, a stale copy read as a new failure, and every
    copy added its tests to the count."""
    if (collection_path.suffix == ".py"
            and not collection_path.stem.isidentifier()):
        return True
    return None


# Hypothesis's deadline (200 ms per example by default) measures speed,
# not correctness, and failed tests under load (known issue 35, AIOS
# DEV_STATUS; Subtask 20d: two-core CI runners). No test here relies on
# it: none is set, unless a test sets one itself.
from hypothesis import settings as _hypothesis_settings  # noqa: E402

_hypothesis_settings.register_profile("no_deadline", deadline=None)
_hypothesis_settings.load_profile("no_deadline")

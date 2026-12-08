"""pytest options for CI (docs/CI.md); loaded by tests/conftest.py.

``--backend NAME`` (inhouse, mem0, graphiti, amem) keeps only the tests
of that memory backend: a test marked ``@pytest.mark.backend(NAME)`` (a
module's ``pytestmark`` too), or parametrized through a ``provider``,
``backend`` or ``make`` argument with the backend's name
(``chroma_inhouse`` or ``in-house`` for inhouse). The session then
fails unless at least one of them passed and none was skipped (a module
skipped at collection included): a backend job whose service was
missing must not pass on skips. Not checked under ``--collect-only``.

``--orphan-skips`` (the unit job): the session fails when a test skips
because a backend's service is missing (Ollama, Neo4j, A-MEM) and
belongs to no backend, so no backend job runs it either.

With ``AIOS_NETWORK_GUARD=1`` (``tests/ci/guard/sitecustomize.py``)
every test that made a request leaving the machine fails, naming it.
"""
import os
import re
import sys

import pytest

BACKENDS = ("inhouse", "mem0", "graphiti", "amem", "langgraph")
# The arguments through which tests are parametrized by backend.
BACKEND_ARGUMENTS = ("provider", "backend", "make")
# The skip reasons of the services the backend jobs provide.
SERVICE_SKIP = re.compile(
    r"needs (a local Ollama|the local Neo4j|agentic-memory)")
ALIASES = {
    "inhouse": "inhouse", "chroma_inhouse": "inhouse",
    "in-house": "inhouse", "mem0": "mem0", "graphiti": "graphiti",
    "amem": "amem", "langgraph": "langgraph",
}


def guard_module():
    """The guard this process runs: the one Python loaded at startup as
    ``sitecustomize`` when its directory is on PYTHONPATH, else the
    package's copy."""
    module = sys.modules.get("sitecustomize")
    if getattr(module, "ENV", None) == "AIOS_NETWORK_GUARD":
        return module
    from tests.ci.guard import sitecustomize as module
    return module


def pytest_addoption(parser):
    parser.addoption(
        "--backend", choices=BACKENDS, default=None,
        help="run only this memory backend's tests; fail unless one "
             "passed and none was skipped (docs/CI.md)")
    parser.addoption(
        "--orphan-skips", action="store_true",
        help="fail when a test skips for a missing backend service and "
             "belongs to no backend (docs/CI.md)")


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "backend(name): a test of one memory backend "
                   "(docs/CI.md), selected by --backend")
    config._backend_outcomes = {"passed": 0, "skipped": [], "failed": 0}
    config._orphan_skips = []
    if os.environ.get("AIOS_NETWORK_GUARD") == "1":
        guard_module().install()


def backend_of(item):
    """The backend a test belongs to, or None."""
    marker = item.get_closest_marker("backend")
    if marker is not None and marker.args:
        return ALIASES.get(marker.args[0], marker.args[0])
    callspec = getattr(item, "callspec", None)
    if callspec is None:
        return None
    for name in BACKEND_ARGUMENTS:
        value = callspec.params.get(name)
        if isinstance(value, str) and value in ALIASES:
            return ALIASES[value]
    return None


def pytest_collection_modifyitems(config, items):
    wanted = config.getoption("--backend")
    if not wanted:
        return
    keep, drop = [], []
    for item in items:
        (keep if backend_of(item) == wanted else drop).append(item)
    if drop:
        config.hook.pytest_deselected(items=drop)
    items[:] = keep


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    report = outcome.get_result()
    if (item.config.getoption("--orphan-skips") and report.skipped
            and report.when in ("setup", "call")
            and backend_of(item) is None
            and SERVICE_SKIP.search(str(report.longrepr))):
        item.config._orphan_skips.append(item.nodeid)
    if not item.config.getoption("--backend"):
        return
    tally = item.config._backend_outcomes
    if report.skipped and report.when in ("setup", "call"):
        tally["skipped"].append(f"{item.nodeid}: {report.longrepr}")
    elif report.when == "call" and report.passed:
        tally["passed"] += 1
    elif report.failed:
        tally["failed"] += 1


def pytest_collectreport(report):
    """A module skipped at collection (``allow_module_level``)."""
    config = getattr(report, "config", None) or _CONFIG.get("config")
    if config is None or not config.getoption("--backend"):
        return
    if report.skipped:
        config._backend_outcomes["skipped"].append(
            f"{report.nodeid}: {report.longrepr}")


_CONFIG = {}


@pytest.hookimpl(tryfirst=True)
def pytest_sessionstart(session):
    _CONFIG["config"] = session.config


def pytest_sessionfinish(session, exitstatus):
    orphans = session.config._orphan_skips
    if orphans:
        sys.stderr.write(
            f"\n--orphan-skips: {len(orphans)} test(s) skipped for a "
            "missing backend service belong to no backend, so no CI job "
            "runs them (mark them @pytest.mark.backend):\n  "
            + "\n  ".join(orphans) + "\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    wanted = session.config.getoption("--backend")
    if not wanted or session.config.getoption("collectonly"):
        return
    tally = session.config._backend_outcomes
    problems = []
    if tally["passed"] == 0:
        problems.append(f"no {wanted} test passed")
    if tally["skipped"]:
        problems.append(f"{len(tally['skipped'])} {wanted} test(s) "
                        "skipped:\n  " + "\n  ".join(tally["skipped"]))
    if problems:
        sys.stderr.write("\n--backend " + wanted + ": "
                         + "; ".join(problems) + "\n")
        session.exitstatus = pytest.ExitCode.TESTS_FAILED


@pytest.fixture(autouse=True)
def _no_request_leaves():
    """Fail the test that made a request leaving the machine."""
    if os.environ.get("AIOS_NETWORK_GUARD") != "1":
        yield
        return
    guard = guard_module()
    before = len(guard.violations)
    yield
    new = guard.violations[before:]
    if new:
        first = new[0]
        pytest.fail(
            f"{len(new)} request(s) would have left the machine; first: "
            f"{first['kind']} {first['target']}\n{first['stack']}",
            pytrace=False)

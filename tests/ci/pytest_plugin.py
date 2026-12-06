"""pytest options for CI (docs/CI.md); loaded by tests/conftest.py.

``--backend NAME`` (inhouse, mem0, graphiti, amem) keeps only the tests
of that memory backend: a test parametrized with the backend's name
(``chroma_inhouse`` or ``in-house`` for inhouse), or marked
``@pytest.mark.backend(NAME)``. The session then fails unless at least
one of them passed and none was skipped: a backend job whose service
was missing must not pass on skips.

With ``AIOS_NETWORK_GUARD=1`` (``tests/ci/guard/sitecustomize.py``)
every test that made a request leaving the machine fails, naming it.
"""
import os
import sys

import pytest

BACKENDS = ("inhouse", "mem0", "graphiti", "amem")
ALIASES = {
    "inhouse": "inhouse", "chroma_inhouse": "inhouse",
    "in-house": "inhouse", "mem0": "mem0", "graphiti": "graphiti",
    "amem": "amem",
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


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "backend(name): a test of one memory backend "
                   "(docs/CI.md), selected by --backend")
    config._backend_outcomes = {"passed": 0, "skipped": [], "failed": 0}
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
    for value in callspec.params.values():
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
    if not item.config.getoption("--backend"):
        return
    tally = item.config._backend_outcomes
    if report.skipped and report.when in ("setup", "call"):
        tally["skipped"].append(f"{item.nodeid}: {report.longrepr}")
    elif report.when == "call" and report.passed:
        tally["passed"] += 1
    elif report.failed:
        tally["failed"] += 1


def pytest_sessionfinish(session, exitstatus):
    wanted = session.config.getoption("--backend")
    if not wanted:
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

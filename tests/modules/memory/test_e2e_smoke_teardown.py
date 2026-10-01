"""Tests for the smoke suite's kernel teardown (Subtask 11 follow-up).

Kernel processes used to survive ``scripts/e2e_smoke.py`` teardown: the
group got one SIGTERM and only the LEADER was waited on, so a child that
outlived the leader was never killed. These tests stand in a fake kernel
(a process whose command line names ``runtime.launch``) that spawns a
child ignoring SIGTERM, and assert ``stop_kernel`` reaps it and reports
the ``no_kernel_leftover`` check.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_e2e_smoke_teardown.py
"""
from __future__ import annotations

import os
import signal
import sys
import tempfile
import time
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts import e2e_smoke  # noqa: E402

# Child: ignores SIGTERM, optionally leaves the group, reports its pid.
_CHILD = """
import os, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
if sys.argv[2] == "setsid":
    os.setsid()
with open(sys.argv[1] + ".tmp", "w") as fh:
    fh.write(str(os.getpid()))
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
time.sleep(120)
"""

# Fake kernel: spawns the child, then dies on the first SIGTERM (default
# disposition) — the leader exits promptly, the child does not.
_LEADER = """
import subprocess, sys, time
subprocess.Popen([sys.executable, "-c", sys.argv[1], sys.argv[2],
                  sys.argv[3], "runtime.launch:child"])
time.sleep(120)
"""


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class StopKernelTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp(prefix="smoke_teardown_")
        self._child_pid = None

    def tearDown(self):
        # Never leave the fake child behind, whatever the code under
        # test did.
        if self._child_pid and _alive(self._child_pid):
            os.kill(self._child_pid, signal.SIGKILL)
        import shutil
        shutil.rmtree(self._dir, ignore_errors=True)

    def _start_fake_kernel(self, child_mode):
        pid_file = os.path.join(self._dir, "child.pid")
        proc = e2e_smoke.start_kernel(
            os.path.join(self._dir, "kernel.log"),
            cmd=[sys.executable, "-c", _LEADER, _CHILD, pid_file,
                 child_mode, "runtime.launch:app"],
        )
        deadline = time.time() + 20
        while not os.path.exists(pid_file):
            self.assertLess(time.time(), deadline, "fake child never started")
            time.sleep(0.05)
        with open(pid_file) as fh:
            self._child_pid = int(fh.read())
        return proc

    def _assert_reaped(self, proc, result):
        self.assertIsNotNone(proc.poll(), "leader still running")
        deadline = time.time() + 5
        while _alive(self._child_pid) and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(_alive(self._child_pid),
                         "child survived kernel teardown")
        self.assertIsInstance(result, tuple)
        ok, detail = result
        self.assertTrue(ok, detail)

    def test_kernel_starts_in_its_own_process_group(self):
        proc = self._start_fake_kernel("group")
        try:
            self.assertEqual(os.getpgid(proc.pid), proc.pid)
            self.assertNotEqual(os.getpgid(proc.pid), os.getpgid(0))
            self.assertEqual(os.getpgid(self._child_pid), proc.pid)
        finally:
            e2e_smoke.stop_kernel(proc, term_wait_s=1.0)

    def test_child_ignoring_sigterm_is_killed_with_the_group(self):
        proc = self._start_fake_kernel("group")
        started = time.time()
        result = e2e_smoke.stop_kernel(proc, term_wait_s=1.0)
        self._assert_reaped(proc, result)
        self.assertIn("SIGKILL", result[1])
        # The SIGTERM grace period was honored before escalating.
        self.assertGreaterEqual(time.time() - started, 1.0)

    def test_stray_outside_the_group_is_found_and_killed(self):
        proc = self._start_fake_kernel("setsid")
        self.assertNotEqual(os.getpgid(self._child_pid), proc.pid)
        result = e2e_smoke.stop_kernel(proc, term_wait_s=1.0)
        self._assert_reaped(proc, result)
        self.assertIn("outside the group", result[1])

    def test_unrelated_process_naming_the_kernel_is_not_touched(self):
        """Only the kernel's own process tree is signalled: a bystander
        started during the run whose command line merely mentions
        runtime.launch (a shell, a tail, a grep) must survive teardown."""
        import subprocess
        proc = self._start_fake_kernel("group")
        bystander = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(120)",
             "tail -f kernel.log # runtime.launch"])
        try:
            ok, detail = e2e_smoke.stop_kernel(proc, term_wait_s=1.0)
            self.assertTrue(ok, detail)
            self.assertIsNone(bystander.poll(), "bystander was killed")
        finally:
            bystander.kill()
            bystander.wait()

    def test_clean_exit_reports_no_leftover_without_sigkill(self):
        proc = e2e_smoke.start_kernel(
            os.path.join(self._dir, "kernel.log"),
            cmd=[sys.executable, "-c", "import time; time.sleep(120)",
                 "runtime.launch:app"],
        )
        ok, detail = e2e_smoke.stop_kernel(proc, term_wait_s=5.0)
        self.assertTrue(ok, detail)
        self.assertNotIn("SIGKILL", detail)

    def test_no_kernel_leftover_is_a_reported_check(self):
        self.assertIn("no_kernel_leftover", e2e_smoke.CHECK_NAMES)


if __name__ == "__main__":
    unittest.main(verbosity=2)

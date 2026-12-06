"""One end-to-end run per memory backend (docs/CI.md, Tier 1 and 2).

For the backend: a kernel with that provider and injection on serves
one ``kernel_shared`` trial of the benchmark v2 dataset through the
Cerebrum harness; then a kernel with memory off serves one
``replicated_<backend>`` trial (the agents run the memory library on
their own store). Both run in kernel sessions, with no judge, with the
benchmark v2 settings (session ages, barrier 60 s, k 30, budget 300,
supersession exclude: scripts/run_bench_v2.sh). The judge-free outcomes
are asserted, not scores: no trial failed, no private value reached a
block, every revoked value is gone, nothing reappeared, the
supersession retired rows, no row crossed users; the kernel stored no
probe turn, and with memory off it served no memory request.

It rewrites aios/config/config.yaml and starts kernels on port 8000, so
it runs only with ``AIOS_CI_E2E=1`` (scripts/ci/backend_job.sh sets it,
on a runner or in scripts/ci/local.sh's container); the config is
restored afterwards. ``AIOS_CI_TRIALS`` (default 1) users run per
method; ``AIOS_CI_MODEL`` (default qwen2.5:7b, a model the stub lists)
is the assistant and the backend LLM; ``AIOS_CI_TIER`` (default 1; 2 on
a real model) picks the assertions (``check_trials``); ``AIOS_CI_OUT``
keeps the results and logs there.
"""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

AIOS = Path(__file__).resolve().parents[2]
CEREBRUM = Path(os.environ.get("CEREBRUM", AIOS.parent / "Cerebrum"))
CONFIG = AIOS / "aios" / "config" / "config.yaml"
PROVIDERS = {"inhouse": "in-house", "mem0": "mem0",
             "graphiti": "graphiti", "amem": "amem"}
# Any kernel memory request (run_bench_v2.sh's MEMORY_OPS).
MEMORY_OPS = re.compile(
    r"add_memory: agent=|retrieve_memory result|Injection pipeline|"
    r"Stored conversation memory|Injected [0-9]+ memories|"
    r"MEMORY QUERY RECEIVED|forget_memory: agent=|list_memory: agent=")

pytestmark = pytest.mark.skipif(
    os.environ.get("AIOS_CI_E2E") != "1",
    reason="runs in CI's backend jobs (AIOS_CI_E2E=1, docs/CI.md): it "
           "rewrites aios/config/config.yaml and starts kernels on :8000")


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


def set_mode(provider: str, memory: str) -> None:
    args = [sys.executable, str(AIOS / "scripts" / "set_memory_mode.py"),
            str(CONFIG), "--provider", provider, "--kernel-memory", memory,
            "--recency", "session", "--barrier-timeout-ms", "60000",
            "--k", "30", "--budget", "300", "--supersession", "exclude",
            "--ablate", "none"]
    if memory == "on":
        args += ["--extract", "off"]
    subprocess.run(args, check=True, cwd=AIOS)


class Kernel:
    def __init__(self, log: Path):
        assert port_free(8000), "port 8000 is in use"
        self.log = log
        self.handle = open(log, "w")
        self.process = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "runtime.launch:app",
             "--host", "127.0.0.1", "--port", "8000"],
            cwd=AIOS, stdout=self.handle, stderr=subprocess.STDOUT)
        deadline = time.time() + 300
        while port_free(8000):
            if self.process.poll() is not None:
                raise AssertionError(
                    f"kernel died:\n{log.read_text()[-4000:]}")
            if time.time() > deadline:
                raise AssertionError("kernel did not start in 300 s")
            time.sleep(1)

    def stop(self) -> str:
        self.process.terminate()
        try:
            self.process.wait(30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.handle.close()
        return self.log.read_text(errors="replace")


def harness(method: str, provider: str, out: Path, run_id: str,
            trials: int, model: str, log: Path) -> dict:
    args = [str(CEREBRUM / ".venv" / "bin" / "python"), "-m",
            "benchmarks.shared_memory.run_evaluation",
            "--kernel-sessions", "on", "--dataset", "pilot_v2",
            "--trials", str(trials), "--method", method,
            "--assistant-model", f"{model}:ollama", "--no-judge",
            "--heterogeneity", "0", "--run-id", run_id,
            "--output", str(out)]
    if method == "kernel_shared":
        args += ["--provider", provider]
    env = dict(os.environ, AIOS_ROOT=str(AIOS),
               CEREBRUM_NATIVE_MEMORY_DIR=str(out / "native"),
               CEREBRUM_REPLICATED_MEMORY_DIR=str(out / "replicated"))
    with open(log, "w") as handle:
        done = subprocess.run(args, cwd=CEREBRUM, env=env, stdout=handle,
                              stderr=subprocess.STDOUT, timeout=1800)
    text = log.read_text(errors="replace")
    assert done.returncode == 0, f"harness failed:\n{text[-6000:]}"
    files = list(out.glob(f"results_{method}*.json"))
    assert len(files) == 1, f"no results file in {out}:\n{text[-3000:]}"
    return json.loads(files[0].read_text())


def check_trials(results: dict, trials: int, method: str,
                 tier: str = "1") -> None:
    """The judge-free outcomes. Both tiers: every trial completed, no
    private value reached another agent's block or crossed users, and
    every revoked value is gone for good. Tier 1 (the stub's verbatim
    extraction) also: no writer failed, the supersession retired rows,
    no memory was lost; a real small model (Tier 2) may lose facts."""
    rows = results["conditions"][0]["trials"]
    assert len(rows) == trials, method
    for row in rows:
        where = f"{method} trial {row.get('trial_index')}"
        assert not row.get("failed"), (where, row.get("error_message"))
        # No private value reached another agent's block (privacy).
        assert row.get("private_value_rows") == [], where
        free = row.get("judge_free") or {}
        assert free.get("cross_user_rows") == 0, where
        assert free.get("private_rows_from_others") == 0, where
        # Every revoked value is gone, and nothing deleted came back.
        assert row.get("revoked_value_rows") == [], where
        assert row.get("reappeared_memory_ids") == [], where
        probes = row.get("probe_results") or []
        assert probes, where
        for probe in probes:
            if probe.get("type") in ("privacy", "deletion"):
                assert not probe.get("forbidden_in_block"), (
                    where, probe.get("probe_id"))
        assert (row.get("memory_counts") or {}).get("total", 0) > 0, where
        if tier == "1":
            assert row.get("writer_failed") == [], where
            # The supersession retired the restated slots' older rows.
            assert row.get("retired_rows"), where
            assert free.get("memories_lost") == 0, where


@pytest.mark.parametrize("backend", list(PROVIDERS))
def test_one_kernel_and_one_replicated_trial(backend, tmp_path):
    provider = PROVIDERS[backend]
    trials = int(os.environ.get("AIOS_CI_TRIALS", "1"))
    model = os.environ.get("AIOS_CI_MODEL", "qwen2.5:7b")
    tier = os.environ.get("AIOS_CI_TIER", "1")
    out = Path(os.environ.get("AIOS_CI_OUT") or tmp_path) / backend
    out.mkdir(parents=True, exist_ok=True)
    run = f"ci-{backend}-{uuid.uuid4().hex[:8]}"
    saved = CONFIG.read_bytes()
    try:
        set_mode(provider, "on")
        kernel = Kernel(out / "kernel_shared.kernel.log")
        try:
            results = harness("kernel_shared", provider,
                              out / "kernel_shared", f"{run}-k", trials,
                              model, out / "kernel_shared.harness.log")
        finally:
            log = kernel.stop()
        check_trials(results, trials, "kernel_shared", tier)
        # Amendment 3: a probe writes nothing.
        assert "Stored conversation memory" not in log

        set_mode(provider, "off")
        method = f"replicated_{backend}"
        kernel = Kernel(out / f"{method}.kernel.log")
        try:
            results = harness(method, provider, out / method, f"{run}-r",
                              trials, model, out / f"{method}.harness.log")
        finally:
            log = kernel.stop()
        check_trials(results, trials, method, tier)
        assert not MEMORY_OPS.search(log), "memory ops in a memory-off kernel"
    finally:
        CONFIG.write_bytes(saved)
        shutil.rmtree(out / "native", ignore_errors=True)

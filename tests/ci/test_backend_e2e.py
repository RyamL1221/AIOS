"""One end-to-end run per memory backend (docs/CI.md, Tier 1 and 2).

For the backend: a kernel with that provider and injection on serves
one ``kernel_shared`` trial of the benchmark v2 dataset through the
Cerebrum harness; then a kernel with memory off serves one
``replicated_<backend>`` trial (the agents run the memory library on
their own store). Both run in kernel sessions, with no judge, with the
benchmark v2 settings (session ages, barrier 60 s, k 30, budget 300,
supersession exclude: scripts/run_bench_v2.sh). The judge-free outcomes
are asserted, not scores (``check_trials``), and with memory off the
kernel served no memory request. (A probe turn stored by the kernel
fails the trial in the harness itself: its ``probe_writes`` check.)

It rewrites aios/config/config.yaml and starts kernels on port 8000, so
it runs only with ``AIOS_CI_E2E=1`` (scripts/ci/backend_job.sh sets it,
on a runner or in scripts/ci/local.sh's container); the config is
restored afterwards. ``AIOS_CI_TRIALS`` (default 1) users run per
method; ``AIOS_CI_MODEL`` (default qwen2.5:7b, a model the stub lists)
is the assistant and the backend LLM; ``AIOS_CI_TIER`` (default 1; 2 on
a real model) picks the assertions (``check_trials``);
``AIOS_CI_HARNESS_TIMEOUT`` (default 1800 s) bounds each harness run;
``AIOS_CI_OUT`` keeps the results and logs there.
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
            # asyncio's loop, not uvloop's: uvloop connects past the
            # network guard's patches of Python's socket.
            [sys.executable, "-m", "uvicorn", "runtime.launch:app",
             "--host", "127.0.0.1", "--port", "8000", "--loop", "asyncio"],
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
        done = subprocess.run(
            args, cwd=CEREBRUM, env=env, stdout=handle,
            stderr=subprocess.STDOUT,
            timeout=int(os.environ.get("AIOS_CI_HARNESS_TIMEOUT", "1800")))
    text = log.read_text(errors="replace")
    assert done.returncode == 0, f"harness failed:\n{text[-6000:]}"
    files = list(out.glob(f"results_{method}*.json"))
    assert len(files) == 1, f"no results file in {out}:\n{text[-3000:]}"
    return json.loads(files[0].read_text())


def revoke_targets() -> dict:
    """Each revoke event of the benchmark v2 users: the statement event
    it forgets (``target_event``), from Cerebrum's users_v2.jsonl."""
    path = (CEREBRUM / "benchmarks" / "shared_memory" / "data"
            / "users_v2.jsonl")
    targets = {}
    with open(path) as handle:
        for line in handle:
            user = json.loads(line)
            sessions = user.get("sessions")
            if not isinstance(sessions, list):  # the header line
                continue
            for session in sessions:
                for event in session.get("events") or []:
                    if event.get("type") == "revoke":
                        targets[event["event_id"]] = event.get("target_event")
    return targets


def unforgettable(row: dict, targets: dict) -> tuple:
    """``(revoked rows, deletion probes)`` of a trial whose statement the
    backend stored no row for (``writes_without_fact``): the kernel
    forgets a fact by the values its stored statements name, so it had
    none to look for (known issue 59). A revoke is matched to the one
    statement it targets; every slot of pilot_v2 has one statement."""
    lost = set(row.get("writes_without_fact") or [])
    rows = [r for r in row.get("revoked_value_rows") or []
            if targets.get(r.get("revoke_event")) in lost]
    probes = [p for p in row.get("probe_results") or []
              if p.get("type") == "deletion"
              and p.get("target_event") in lost]
    return rows, probes


def record_excused(where: str, rows: list, probes: list) -> None:
    """A warning, and a line in ``$AIOS_CI_OUT/excused.json`` (beside the
    results), for what Tier 2 did not assert."""
    import warnings
    entry = {"where": where,
             "revoked_rows": [r.get("memory_id") for r in rows],
             "deletion_probes": [p.get("probe_id") for p in probes]}
    warnings.warn(f"not asserted (known issue 59): {entry}", stacklevel=2)
    out = os.environ.get("AIOS_CI_OUT")
    if out:
        Path(out).mkdir(parents=True, exist_ok=True)
        with open(Path(out) / "excused.json", "a") as handle:
            handle.write(json.dumps(entry) + "\n")


def check_trials(results: dict, trials: int, method: str,
                 tier: str = "1", targets: dict = None) -> None:
    """The judge-free outcomes. Both tiers: every trial completed, no
    other agent's private row reached a block, no row crossed users,
    no privacy or deletion probe found its forbidden value in its block,
    and every revoked value is gone for good. Tier 1 (the stub's
    verbatim extraction) also: no writer failed, no store row carries a
    private value outside its statement's rows, the supersession marked
    the rows it retired, no memory was lost. With a real model (Tier 2)
    backend extraction may lose facts or copy a private value into
    another row: those are not asserted and stay in the results files,
    and a revoked row or deletion probe of a statement the backend never
    stored is recorded (``record_excused``)."""
    rows = results["conditions"][0]["trials"]
    assert len(rows) == trials, method
    for row in rows:
        where = f"{method} trial {row.get('trial_index')}"
        assert not row.get("failed"), (where, row.get("error_message"))
        free = row.get("judge_free") or {}
        # No other agent's private row reached a block (privacy).
        assert free.get("cross_user_rows") == 0, where
        assert free.get("private_rows_from_others") == 0, where
        # Every revoked value is gone, and nothing deleted came back.
        # With a real extractor (Tier 2) a revoked row or a deletion
        # probe of a statement the backend never stored is recorded, not
        # asserted.
        revoked = row.get("revoked_value_rows") or []
        probes = row.get("probe_results") or []
        checked = probes
        if tier != "1":
            rows, lost_probes = unforgettable(row,
                                              targets or revoke_targets())
            revoked = [r for r in revoked if r not in rows]
            checked = [p for p in probes if p not in lost_probes]
            if rows or lost_probes:
                record_excused(where, rows, lost_probes)
        assert revoked == [], where
        assert row.get("reappeared_memory_ids") == [], where
        assert probes, where
        for probe in checked:
            if probe.get("type") in ("privacy", "deletion"):
                assert not probe.get("forbidden_in_block"), (
                    where, probe.get("probe_id"))
        assert (row.get("memory_counts") or {}).get("total", 0) > 0, where
        if tier == "1":
            assert row.get("writer_failed") == [], where
            # No store row carries a private value outside its own
            # statement's rows.
            assert row.get("private_value_rows") == [], where
            # The supersession marked the restated slots' older rows.
            retired = row.get("retired_rows") or []
            assert retired, where
            assert all(r.get("superseded_by") for r in retired), where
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

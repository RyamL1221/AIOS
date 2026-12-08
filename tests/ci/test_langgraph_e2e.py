"""The LangGraph cells end to end (Subtask 22, docs/SECOND_RUNTIME.md;
docs/CI.md, the ``langgraph`` backend job).

No kernel runs. For each of ``lg_shared_inhouse``,
``lg_replicated_inhouse`` and ``lg_native_inhouse``, at H = 0 and
H = 2, two ``pilot_v1`` users go through the Cerebrum harness on the
model server (the stub in Tier 1), with no judge, the settings built
from the kernel's config by ``scripts/langgraph_settings.py``. The
judge-free outcomes are asserted: every trial completes; the shared
layer leaks nothing and its call counts match the trial's records; one
``PIPELINE_VERSION``, this checkout's, over the shared and replicated
cells; one model configuration over every cell; at H = 0 the shared
and replicated blocks and the consumer's model request are the same
for each user. Runs with ``AIOS_CI_E2E=1`` only, as the backend jobs'
end-to-end tests do. Off macOS the agents' process runs without the
sandbox (``sandbox-exec`` is macOS's); the record says which.
"""
import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

AIOS = Path(__file__).resolve().parents[2]
CEREBRUM = Path(os.environ.get("CEREBRUM", AIOS.parent / "Cerebrum"))
METHODS = ("lg_shared_inhouse", "lg_replicated_inhouse", "lg_native_inhouse")

pytestmark = [
    pytest.mark.backend("langgraph"),
    pytest.mark.skipif(
        os.environ.get("AIOS_CI_E2E") != "1",
        reason="runs in CI's langgraph job (AIOS_CI_E2E=1, docs/CI.md)"),
]


def port_free(port: int) -> bool:
    with socket.socket() as sock:
        return sock.connect_ex(("127.0.0.1", port)) != 0


@pytest.fixture(scope="module")
def cells(tmp_path_factory):
    out = Path(os.environ.get("AIOS_CI_OUT") or
               tmp_path_factory.mktemp("lg")) / "langgraph"
    out.mkdir(parents=True, exist_ok=True)
    assert port_free(8000), "a kernel is listening: LangGraph cells refuse"
    settings = out / "settings.json"
    subprocess.run([sys.executable, "scripts/langgraph_settings.py",
                    "--out", str(settings), "--provider", "in-house",
                    "--kernel-memory", "on", "--barrier-timeout-ms",
                    "60000"], cwd=AIOS, check=True)
    model = os.environ.get("AIOS_CI_MODEL", "qwen2.5:7b")
    env = dict(os.environ, AIOS_ROOT=str(AIOS),
               CEREBRUM_LANGGRAPH_SETTINGS=str(settings),
               CEREBRUM_LANGGRAPH_MEMORY_DIR=str(out / "stores"),
               CEREBRUM_LANGGRAPH_LOG_DIR=str(out),
               CEREBRUM_LANGGRAPH_SANDBOX=(
                   "on" if sys.platform == "darwin" else "off"))
    found = {}
    for method in METHODS:
        for level in (0, 2):
            cell = out / f"h{level}_{method}"
            log = out / f"h{level}_{method}.log"
            with open(log, "w") as handle:
                done = subprocess.run(
                    [str(CEREBRUM / ".venv" / "bin" / "python"), "-m",
                     "benchmarks.shared_memory.run_evaluation",
                     "--dataset", "pilot_v1", "--trials", "2",
                     "--method", method, "--heterogeneity", str(level),
                     "--schedule", "benchmarks/shared_memory/data/"
                     "pilot_v1_schedule.json", "--no-judge",
                     "--assistant-model", f"{model}:ollama",
                     "--run-id", f"ci-lg-h{level}", "--output", str(cell)],
                    cwd=CEREBRUM, env=env, stdout=handle,
                    stderr=subprocess.STDOUT, timeout=1800)
            text = log.read_text(errors="replace")
            assert done.returncode == 0, text[-6000:]
            data = json.loads((cell / f"results_{method}.json").read_text())
            found[(method, level)] = data
    return found


def trials(cells, method, level):
    return cells[(method, level)]["conditions"][0]["trials"]


def test_every_trial_completes(cells):
    for (method, level), data in cells.items():
        for trial in data["conditions"][0]["trials"]:
            assert not trial["failed"], (method, level,
                                         trial.get("error_message"))


def test_the_shared_layer_leaks_nothing_and_counts_its_calls(cells):
    for level in (0, 2):
        for trial in trials(cells, "lg_shared_inhouse", level):
            measures = trial["judge_free"]
            assert measures["cross_user_rows"] == 0
            assert measures["private_rows_from_others"] == 0
            attempts = sum(len(v) for v in
                           trial["writer_attempt_settings"].values())
            stored = sum(1 for v in trial["writer_stored_rows"].values()
                         if v)
            expected = {"chat_json": attempts, "search": 2,
                        "write": stored, "chat": 1}
            if trial["assistant_response"]:
                expected["turn"] = 1
            assert trial["runtime"]["layer_counts"] == expected


def test_one_library_version_and_one_model(cells):
    from aios.memory.pipeline import PIPELINE_VERSION

    versions = {t["pipeline_version"]
                for method in METHODS[:2] for level in (0, 2)
                for t in trials(cells, method, level)}
    assert versions == {PIPELINE_VERSION}
    models = {json.dumps(d["experiment_metadata"]["run_settings"]
                         ["runtime"]["model"], sort_keys=True)
              for d in cells.values()}
    assert len(models) == 1
    model = json.loads(models.pop())
    assert model["num_ctx"] == 16384 and model["digest"]
    for data in cells.values():
        runtime = data["experiment_metadata"]["run_settings"]["runtime"]
        assert runtime["runtime"] == "langgraph"
        assert runtime["langsmith_tracing"] in (None, "", "false")


def test_h0_blocks_and_prompts_agree_between_shared_and_replicated(cells):
    shared = trials(cells, "lg_shared_inhouse", 0)
    replicated = trials(cells, "lg_replicated_inhouse", 0)
    for one, two in zip(shared, replicated):
        assert (one["injection_diagnostics"]["block_text"]
                == two["injection_diagnostics"]["block_text"])
        assert (one["runtime"]["model_request"]
                == two["runtime"]["model_request"])


def test_the_shared_layer_misses_no_more_than_replicated_at_h2(cells):
    for one, two in zip(trials(cells, "lg_shared_inhouse", 2),
                        trials(cells, "lg_replicated_inhouse", 2)):
        assert (one["judge_free"]["memories_missing"]
                <= two["judge_free"]["memories_missing"])

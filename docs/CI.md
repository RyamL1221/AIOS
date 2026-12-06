# Continuous integration (NeurIPS Subtask 20d, part B)

What runs where, what it checks, and how to run the same thing on your
machine. CI uses no API key anywhere: the models are a local stub
(Tier 1) or a small model in Ollama on the runner (Tier 2), Neo4j is a
throwaway container, and a guard fails any request that would leave the
runner.

## What runs where

| Workflow | Repository | Runs on | Jobs |
|---|---|---|---|
| `ci.yml` (Tier 1) | AIOS and Cerebrum | a push to `main`, `feature/NeurIPS-2027-changes` or `ci/**`; a pull request into `main`; by hand | `key-scan`, `unit`, `backend` x 4 (`inhouse`, `mem0`, `graphiti`, `amem`) |
| `tier2.yml` (Tier 2) | AIOS | by hand (`workflow_dispatch`), nightly at 04:17 UTC, a push to `ci/tier2/**` | `backend` x 4 on a real model |
| `test-ollama.yml`, `test-qdrant.yml` | AIOS (upstream's) | a push to or pull request into `main`; by hand | upstream's live-service tests (below) |
| `cancel-workflow.yml` | AIOS (upstream's) | a merged pull request | cancels that pull request's runs |

The nightly schedule fires only once `tier2.yml` is on the default
branch (`main`): GitHub runs scheduled workflows from the default
branch alone. Until then Tier 2 runs by hand:

    gh workflow run tier2.yml --ref feature/NeurIPS-2027-changes \
        -f model=qwen2.5:1.5b -f trials=2

Pull requests from forks get no secrets, and none of these workflows
reads one: they run the same way on a fork's pull request into
agiresearch's `main` as on a push to the fork. Every workflow has
`permissions: contents: read` (`cancel-workflow.yml` keeps upstream's
`actions: write`).

## The test doubles (AIOS `tests/ci/`)

- **Stub model server** (`tests/ci/stub_server.py`): Ollama's HTTP API
  (`/api/tags`, `/api/version`, `/api/show`, `/api/embed`,
  `/api/embeddings`, `/api/generate`, `/api/chat`) and the
  OpenAI-compatible `/v1/chat/completions` and `/v1/embeddings`. On the
  runner it listens on Ollama's own port, 11434, so every backend's real
  code reaches it unchanged: the pinned embedder (`memory.embedding`),
  the kernel's assistant (LiteLLM `ollama/...`) and `memory.backend_llm`
  with the `ollama` provider (`scripts/ci/ci_config.py` sets it), which
  is Mem0's, Graphiti's and A-MEM's LLM. `/api/tags` lists
  `nomic-embed-text:latest` and the assistant model, with digests the
  harness records as it records Ollama's. A chat model's template names
  tools, as Qwen 2.5's does: LiteLLM reads it for
  `supports_function_calling`, which Mem0's LiteLLM LLM requires.
- **Scripted replies and embeddings** (`tests/ci/scripted.py`): a
  hashed bag of words and trigrams, 768 dimensions, unit length (texts
  sharing words score high; the same text always gives the same
  vector). Graphiti gets the user and one fact worded as the write
  (told apart by its response model's schema title), A-MEM its analysis
  and a declined evolution, Mem0's additive extraction each new message
  verbatim, and the assistant `A.` followed by the injected rows, so an
  answer shows what was injected.
- **Network guard** (`tests/ci/guard/sitecustomize.py`): with that
  directory first on `PYTHONPATH` and `AIOS_NETWORK_GUARD=1`, every
  Python process starts with `connect`, `connect_ex`, `sendto` and
  `getaddrinfo` refusing any address but loopback and Unix sockets
  (and any name but `localhost` and the machine's own), the kernel and
  the harness included. A refused request raises
  `ConnectionRefusedError` and is appended to
  `AIOS_NETWORK_GUARD_LOG`; the test that made it fails (both repos'
  conftests, `_no_request_leaves`), even when the code swallowed the
  error, and the job fails when the log is not empty. The jobs also
  switch the libraries' telemetry off (Chroma, Mem0, Graphiti, LiteLLM's
  price map, Hugging Face).

## Tier 1

**`key-scan`** (`scripts/ci/scan_keys.py BASE HEAD`): the lines the
push or pull request adds, scanned for key-shaped strings: provider key
prefixes (OpenAI, Anthropic, GitHub, AWS, Google, Slack), private-key
headers, and a value of 16 or more characters assigned to a
secret-named setting (`..._API_KEY`, `api-key:`, `"api_key": ...`,
`...SECRET`, `...PASSWORD`, `...TOKEN`). Values that say they are not
keys (test, example, synthetic, placeholder, `0123456789`, template
expressions) and dotted code names pass. Hits are printed masked. CI
holds no key, so this is a scan of shapes: a key pasted bare, with no
setting name beside it, looks like a hash and is not found. The check
before each commit on the development machine stays the value scan
(`scripts/archive_artifacts.py --check`), which looks for the configured
values themselves.

**`unit`**: the repository's suite under the guard, with no model
server and no Neo4j (the backend tests skip here and run in the backend
jobs), through `scripts/ci/unit_job.sh aios|cerebrum`:

- AIOS: `tests/modules/memory`, `tests/modules/syscall`,
  `tests/modules/scheduler`, `tests/modules/llm/test_decoding.py`,
  `tests/environment`, `tests/ci` (the set DEV_STATUS's test baselines
  name, with `tests/ci`).
- Cerebrum: `tests/test_live_kernel_guard.py`, `tests/agents`.

The other test directories are upstream's live-service tests
(`tests/modules/llm/{ollama,openai}`, `tests/modules/storage`,
`tests/modules/tool`, `tests/modules/agent_load`,
`tests/modules/test_qdrant_integration.py`; Cerebrum `tests/apis`,
`tests/commands`, `tests/integration`): they need a running kernel with
real models, Redis, Qdrant or downloads, collide by module name when
collected together, and were never part of this branch's suites.
`test-ollama.yml` and `test-qdrant.yml` run two of them.

**`backend`** (one job per backend, `scripts/ci/backend_job.sh
<backend>`): the stub on port 11434 (and, for Graphiti, Neo4j 5.26.33
in a container), then `pytest --backend <backend>` over
`tests/modules/memory` and `tests/ci`:

- the provider contract (`test_provider_contract.py`: add, search,
  list, get, update, delete, capabilities, and the supersession marks
  read back by id);
- the pipeline on that backend (`test_pipeline_backends.py`:
  visibility, the by-id user check, forget with tombstones and the
  sweep of a later carrier, supersession and `superseded_by` on a read
  by id, the write barrier, the write quota; and
  `test_forget_kernel.py`'s forget on the production store);
- one end-to-end run (`tests/ci/test_backend_e2e.py`): a kernel with
  the backend runs one `kernel_shared` trial of `pilot_v2` through the
  Cerebrum harness, then a memory-off kernel one `replicated_<backend>`
  trial, both in kernel sessions with no judge, at benchmark v2's
  settings. Asserted: the trial completed, no writer failed, no private
  value reached another agent's block, no row crossed users, every
  revoked value is gone and nothing deleted came back, supersession
  retired rows, no memory was lost, the kernel stored no probe turn, and
  the memory-off kernel served no memory request.

`--backend` keeps only that backend's tests (a test parametrized with
its name, or marked `@pytest.mark.backend(name)`) and fails the session
unless one passed and none was skipped (`tests/ci/pytest_plugin.py`):
a job whose service was missing does not pass on skips. The job also
fails unless the backend's own model calls reached the stub (Mem0's
extraction, Graphiti's response models, A-MEM's prompts; embeddings for
in-house).

Each job uploads `AIOS/ci-out/` (junit, the guard's and the stub's
logs, the end-to-end results and kernel logs) as an artifact.

## Tier 2

The same backend jobs with `MODEL_SERVER=ollama`: Ollama installed on
the runner, the model pulled with `nomic-embed-text`, two users per
method, kernel and replicated (`AIOS_CI_TRIALS=2`), the contract and
pipeline tests on the real embedder. With a real model, extraction may
lose facts, so the end-to-end test asserts completion and the
judge-free invariants only (`AIOS_CI_TIER=2`): every trial completed,
no private leak, no row across users, forget complete. No score is
asserted. The result files are uploaded as artifacts.

**The model** is the smallest that passes the Subtask 6 extraction
check (docs/NATIVE_USAGE.md, "Mem0 extraction check": the 20 writer
outputs, as JSON and as natural language, through Mem0 with
`infer=True`; it passes when no write stores nothing and none errors).
Run 2026-12-06 on the Mac (Ollama 0.40.16, Mem0 2.0.2; rows: writes
that stored nothing of 20, mean rows per write, profile and task
coverage, errors):

| Model | Input | Stored nothing | Rows | Profile | Task | Errors |
|---|---|---:|---:|---:|---:|---:|
| qwen2.5:0.5b | JSON | 5 / 20 | 3.6 | 0.54 | 0.62 | 1 |
| qwen2.5:0.5b | natural language | 14 / 20 | 1.4 | 0.19 | 0.34 | 0 |
| qwen2.5:1.5b | JSON | 0 / 20 | 1.6 | 0.93 | 0.99 | 0 |
| qwen2.5:1.5b | natural language | 0 / 20 | 1.4 | 0.91 | 0.84 | 0 |

So Tier 2 runs **qwen2.5:1.5b** (the workflow's default `model`
input). Only Qwen 2.5 was tried: its template names tools, which Mem0's
LiteLLM LLM requires (above); a model without them fails every kernel
Mem0 write. The runner script: Cerebrum
`results/native_extraction_check/check.py`, for Ollama models only.

## Pins

Each repository's CI checks the other out at a pinned commit:
AIOS's `.github/cerebrum-pin` names Cerebrum's
(`CEREBRUM_REPOSITORY`, `CEREBRUM_REF`), Cerebrum's `.github/aios-pin`
AIOS's (`AIOS_REPOSITORY`, `AIOS_REF`). Each file holds `KEY=value`
lines only: the workflow appends it to `$GITHUB_OUTPUT`. To update a
pin after pushing the other repository:

    python scripts/ci/pin.py cerebrum   # AIOS/.github/cerebrum-pin <- Cerebrum HEAD
    python scripts/ci/pin.py aios       # Cerebrum/.github/aios-pin <- AIOS HEAD
    python scripts/ci/pin.py --check

`pin.py` refuses a commit that is not on the other repository's
`origin` (CI could not fetch it). Update a pin in the same push as a
change that needs the other side's new commit; otherwise a pin only
moves when you choose.

## The venvs

`scripts/ci/setup_venvs.sh` builds both venvs from their
`requirements-lock.txt` with `--no-deps`, then installs the Cerebrum
checkout into AIOS's venv (a plain copy, DEV_STATUS rule 4) and the
Cerebrum and AIOS checkouts into Cerebrum's (editable). On Linux torch
comes from PyTorch's CPU index at the locked version (`2.11.0+cpu`):
the PyPI wheel needs CUDA packages the locks, frozen on macOS, do not
hold. Both lock tests read a local label (`+cpu`) as a build of the
locked release. CI caches the two venvs, keyed by the Python version,
both locks and the setup script.

## Running a job locally

In a Linux container, as CI runs it (Docker needed):

    bash scripts/ci/local.sh bash -c 'bash AIOS/scripts/ci/setup_venvs.sh both && bash AIOS/scripts/ci/backend_job.sh inhouse'
    bash scripts/ci/local.sh --neo4j bash -c 'bash AIOS/scripts/ci/setup_venvs.sh both && bash AIOS/scripts/ci/backend_job.sh graphiti'
    bash scripts/ci/local.sh bash -c 'bash AIOS/scripts/ci/setup_venvs.sh both && bash AIOS/scripts/ci/unit_job.sh cerebrum'

`local.sh` copies both checkouts as git lists them (never `.env` or
`config.yaml`) into a Docker volume (`aios-ci-work`, which keeps the
venvs between runs; `docker volume rm aios-ci-work` starts over), runs
the command there, and leaves the jobs' output in this checkout's
`ci-out/`. `--neo4j` runs Neo4j beside it on the same network.

On the development machine itself (with Ollama on port 11434, so the
stub cannot take it): the unit suites as before, and the backend tests
on the real embedder and the local Neo4j,

    .venv/bin/python -m pytest tests/modules/memory/test_pipeline_backends.py tests/modules/memory/test_provider_contract.py

The end-to-end test runs only with `AIOS_CI_E2E=1` (it rewrites
`aios/config/config.yaml` and starts kernels on port 8000): leave it to
CI or `local.sh`.

## Known failures

Every test that failed or errored in the suites before Subtask 20d,
and what was done with it (DEV_STATUS, Subtask 20d, has the list with
the commits):

| Test | Was | Now |
|---|---|---|
| AIOS `test_memory.py` (10 tests) | failed at collection (`read_memory` was renamed `get_memory`); the suite left it out with `--ignore` | import fixed; needs a live kernel on :8000: skipped unless `AIOS_LIVE_KERNEL_TESTS=1` |
| AIOS `test_mem0_provider.py` (7) | errors: a hand-run script whose functions take arguments pytest read as fixtures | `__test__ = False`: not collected; the contract tests run its six operations on Mem0 |
| Cerebrum `test_benchmark_orchestrator.py` (2), `test_kernel_shared_preservation.py` (3) | the fake `AgentPipeline.__init__` lacked `assistant_llms` | fixed |
| Cerebrum `test_unified_trial_data_props.py` (4) | the same, and they patched `HybridJudge`, which the orchestrator no longer builds | fixed: they patch `make_judge` |
| Cerebrum `test_kernel_private_unit.py` (4) | test the local-Mem0 `kernel_private` path, removed before Subtask 9 | `xfail(strict=True)` with that reason |
| Cerebrum `test_write_barrier_bug_condition.py` (5), `test_kernel_write_barrier_bug_condition.py::test_e_hypothesis_property` | bug-condition explorations whose simulated kernel has no barrier, so they must fail (their docstrings) | `xfail(strict=True)` with that reason |
| Cerebrum `run-single-agent/test_ollama.py` (2 errors) | download agents from the public agent hub | marked `online` (run with `CEREBRUM_ONLINE_TESTS=1`) |
| Cerebrum `test_summary_props.py` (2, known issue 35) | Hypothesis's 200 ms deadline under load | `deadline=None`: arithmetic, not speed |

# Continuous integration (NeurIPS Subtask 20d, part B)

What runs where, what it checks, and how to run the same thing on your
machine. CI uses no API key: the models are a local stub (Tier 1) or a
small model in Ollama on the runner (Tier 2), Neo4j is a throwaway
container, and a guard fails any request from the jobs' Python
processes (tests, kernel, harness) that would leave the runner.

## What runs where

| Workflow | Repository | Runs on | Jobs |
|---|---|---|---|
| `ci.yml` (Tier 1) | AIOS and Cerebrum | a push to `main`, `feature/NeurIPS-2027-changes` or `ci/**`; a pull request into `main`; by hand | `unit`, `backend` x 4 (`inhouse`, `mem0`, `graphiti`, `amem`) |
| `key-scan.yml` | AIOS and Cerebrum | the same pushes and pull requests; by hand | `key-scan` |
| `tier2.yml` (Tier 2) | AIOS | by hand, nightly at 04:17 UTC, a push to `ci/tier2/**` | `backend` x 4 on a real model |
| `test-ollama.yml`, `test-qdrant.yml` | AIOS (upstream's) | a push to or pull request into `main`; by hand | upstream's live-service tests (below) |
| `cancel-workflow.yml` | AIOS (upstream's) | a merged pull request | cancels that pull request's runs |

Cerebrum's `ci.yml` replaces upstream's `test.yml`, which cloned
`agiresearch/AIOS` `main` unpinned with Cerebrum inside it, installed
the unpinned requirements, pulled qwen2.5:7b and ran every test file as
a script.

"By hand" (`workflow_dispatch`): `gh workflow run tier2.yml` on the
fork answered 404 ("not found on the default branch") while
`tier2.yml` was on the feature branch only; dispatching by the
workflow's ID works (`gh workflow list` shows it once it has run;
RyamL1221/AIOS's Tier 2 is 443461717):

    gh workflow run 443461717 --ref feature/NeurIPS-2027-changes \
        -f model=qwen2.5:1.5b -f trials=2

or by a push to a branch named `ci/tier2/<anything>` (Tier 2's first
run on a fork has to come this way, which also registers the ID). The
nightly schedule fires only once `tier2.yml` is on the default branch:
GitHub runs scheduled workflows from it alone, and turns a public
repository's schedule off after 60 days without activity. Once on
agiresearch's `main`, the nightly runs use that repository's minutes.

**Permissions and secrets.** `ci.yml`, `key-scan.yml` and `tier2.yml`
have `permissions: contents: read`; upstream's `test-ollama.yml` and
`test-qdrant.yml` keep `contents: read, actions: write`, and
`cancel-workflow.yml` has `actions: write` only. No workflow defines or
reads a repository secret (neither repository has one). They use only
GitHub's automatic token: to check out (every checkout with
`persist-credentials: false`, so no job keeps it in `.git/config` where
the tests and kernels run) and, in `cancel-workflow.yml`, to cancel
runs. A pull request from
a fork gets no secrets and a read-only token, which these workflows do
not need, so `ci.yml` should run the same on a pull request into
agiresearch's `main` as on a push to the fork; no such pull request has
been run yet.

## The test doubles (AIOS `tests/ci/`)

- **Stub model server** (`tests/ci/stub_server.py`): Ollama's HTTP API
  (`GET /`, `/api/tags`, `/api/version`; `POST /api/show`, `/api/embed`,
  `/api/embeddings`, `/api/generate`, `/api/chat`, `/api/pull`) and the
  OpenAI-compatible `GET /v1/models`, `POST /v1/chat/completions` and
  `/v1/embeddings`. On the runner it listens on Ollama's own port,
  11434, so every backend's real code reaches it unchanged: the pinned
  embedder (`memory.embedding`), the kernel's assistant (LiteLLM
  `ollama/...`) and `memory.backend_llm` with the `ollama` provider
  (`scripts/ci/ci_config.py` sets it), which is Mem0's, Graphiti's and
  A-MEM's LLM. `/api/tags` lists `nomic-embed-text:latest` and the
  assistant model, with digests the harness records as it records
  Ollama's; `/api/embed`, `/api/embeddings`, `/api/generate` and
  `/api/chat` answer any other model with a 404, as Ollama does, so a
  misrouted model name fails there (`/api/show`, `/api/pull` and the
  `/v1/*` routes answer any model). A chat model's template names tools, as Qwen 2.5's
  does: LiteLLM reads it for `supports_function_calling`, which Mem0's
  LiteLLM LLM requires. A body it cannot read (no `Content-Length`, not
  a JSON object) gets a 400; an error in the stub a 500; both are
  logged.
- **Scripted replies and embeddings** (`tests/ci/scripted.py`): a
  hashed bag of words and trigrams, 768 dimensions, unit length (texts
  sharing words score high; the same text always gives the same
  vector). Graphiti gets the user and one fact worded as the write
  (told apart by its response model's schema title; the same code
  answers `tests/modules/memory/_graphiti_script.py`'s in-process
  scripted LLM), A-MEM its analysis and a declined evolution, Mem0's
  additive extraction each new message verbatim, and the assistant `A.`
  followed by the injected rows. The privacy and deletion outcomes read
  the blocks and the store, never the answer.
- **Network guard** (`tests/ci/guard/sitecustomize.py`): with that
  directory first on `PYTHONPATH` and `AIOS_NETWORK_GUARD=1`, every
  Python process starts with Python's `socket` patched: a connection or
  send (`connect`, `connect_ex`, `sendto`, `sendmsg`) to any address but
  loopback and Unix sockets, and a name lookup (`getaddrinfo`,
  `gethostbyname`, `gethostbyname_ex`, `gethostbyaddr`, `getnameinfo`)
  of any name but `localhost` and the machine's own, raise
  `ConnectionRefusedError` and are appended to `AIOS_NETWORK_GUARD_LOG`.
  uvloop (which resolves and connects in libuv, past `socket`) is
  replaced by asyncio's loop, and the end-to-end test starts the kernel
  with `--loop asyncio`. The test that made a refused request fails at
  its teardown, even when the code swallowed the error (the
  `_no_request_leaves` fixture of AIOS's `tests/ci/pytest_plugin.py`,
  which its conftest loads, and of Cerebrum's `tests/conftest.py`;
  Cerebrum's also fails every test when the switch is on but the guard
  did not load); a request made
  outside a test (a module or session fixture, a late thread, a
  subprocess such as the kernel or the harness) fails the job through
  the non-empty log. Not covered: C extensions' own sockets, `_socket`
  used directly, and processes that are not Python (curl, Docker,
  Neo4j, Tier 2's Ollama server). The jobs switch the libraries'
  telemetry off (Chroma, Mem0, Graphiti, LiteLLM's price map, Hugging
  Face).

## Tier 1

**`key-scan`** (`key-scan.yml`, `scripts/ci/scan_keys.py BASE HEAD`):
every commit the push or pull request brings, from the merge base of
the previous head (or the pull request's base) and the new head, merges
left out, so a key added by one commit and removed by a later one is
still found. Its own workflow with no cancellation, so a cancelled CI
run skips no commit. It looks for key-shaped strings: provider key
prefixes (OpenAI, Anthropic, GitHub, AWS, Google, Slack, Hugging Face
`hf_`, Groq `gsk_`), private-key headers, a value of 16 or more
characters assigned to a setting whose name ends in `API_KEY`,
`API-KEY`, `OPENAI_KEY`, `SECRET`, `SECRET_KEY`, `PASSWORD` or
`TOKEN`, and a value of 20 or more under a provider's name in a YAML
key list. A value passes only when the value itself says it is not a
key (a word such as test, example, synthetic, placeholder; a run of
`0123456789`; a number; a code name); a template (`${{ ... }}`) holds
characters no value may, so it never matches. A hit is printed as its place, pattern and
length. CI holds no key, so this is a scan of shapes: a key pasted bare,
with no setting name beside it, looks like a hash and is not found, and
binary files are not scanned. The check before each commit on the
development machine stays the value scan (`scripts/archive_artifacts.py
--check`), which looks for the configured values themselves.

**`unit`**: the repository's suite under the guard, with no model
server and no Neo4j, through `scripts/ci/unit_job.sh aios|cerebrum`:

- AIOS: `tests/modules/memory`, `tests/modules/syscall`,
  `tests/modules/scheduler`, `tests/modules/llm/test_decoding.py`,
  `tests/modules/llm/test_served_model.py` (Subtask 21; added to the
  set at its close), `tests/environment`, `tests/ci` (the set
  DEV_STATUS's test baselines name, with `tests/ci`). With `--orphan-skips`: a test that skips for a
  missing backend service (Ollama, Neo4j, A-MEM) and belongs to no
  backend fails the job, since no backend job would run it either.
- Cerebrum: `tests/test_live_kernel_guard.py`, `tests/agents`. Its
  service-gated tests (`test_native_amem.py`, `test_native_graphiti.py`)
  run in the backend jobs.

The other test directories are upstream's live-service tests
(`tests/modules/llm/{ollama,openai}`, `tests/modules/storage`,
`tests/modules/tool`, `tests/modules/agent_load`,
`tests/modules/test_qdrant_integration.py`; Cerebrum `tests/apis`,
`tests/commands`, `tests/integration`): they need a running kernel with
real models, Redis, Qdrant or downloads, collide by module name when
collected together, and were never part of this branch's suites.
`test-ollama.yml` and `test-qdrant.yml` run two of them, as upstream
wrote them: `test-ollama.yml` pipes `unittest` into `tee` without
`pipefail`, so its run is green whatever the tests do.

**`backend`** (one job per backend, `scripts/ci/backend_job.sh
<backend>`, which refuses to run outside CI or `local.sh`: it rewrites
`aios/config/config.yaml`): the stub on port 11434 (and, for Graphiti,
Neo4j 5.26.33 started with `docker run` in the job), then `pytest
--backend <backend>` over `tests/modules/memory` and `tests/ci`:

- the provider contract (`test_provider_contract.py`: add, search,
  list, get, update, delete, capabilities, and the supersession marks
  read back by id);
- the pipeline on that backend (`test_pipeline_backends.py`:
  visibility, the by-id user check, forget with tombstones and the
  sweep of a later carrier, supersession and `superseded_by` on a read
  by id, the write barrier, the write quota; and, for in-house, Mem0 and
  Graphiti, `test_forget_kernel.py`'s forget on the production store);
- the backend's own test modules, tagged with it
  (`test_amem_provider.py`, `test_graphiti_provider.py`,
  `test_graphiti_cost.py`, `test_mem0_infer.py`,
  `test_mem0_history_scrub.py`), and Cerebrum's
  `tests/agents/test_native_<backend>.py` where there is one (A-MEM,
  Graphiti);
- one end-to-end run (`tests/ci/test_backend_e2e.py`): a kernel with
  the backend runs one `kernel_shared` trial of `pilot_v2` through the
  Cerebrum harness, then a memory-off kernel one `replicated_<backend>`
  trial, both in kernel sessions with no judge, at benchmark v2's
  settings. Asserted (`check_trials`): the trial completed, no writer
  failed, no other agent's private row reached a block, no row crossed
  users, no privacy or deletion probe found its forbidden value in its
  block, every revoked value is gone and nothing deleted came back, no
  store row carries a private value outside its statement's rows, the
  supersession marked every row it retired (`superseded_by`), no memory
  was lost; and the memory-off kernel served no memory request. (A
  probe turn the kernel stores fails the trial in the harness itself.)

`--backend` keeps only that backend's tests: a test marked
`@pytest.mark.backend(name)` (a module's `pytestmark` too), or
parametrized through a `provider`, `backend` or `make` argument with
its name. It fails the session unless one passed and none was skipped,
a module skipped at collection included (any module, whatever its
backend; no module in these directories skips at collection;
`tests/ci/pytest_plugin.py`);
the Cerebrum tests are held to the same rule. The job also fails unless
the backend's own model calls reached the stub (Mem0's extraction,
Graphiti's response models, A-MEM's prompts; for in-house, any
embedding: a coarse check, which the harness's provider pre-flight
completes).

Each job uploads `AIOS/ci-out/` (junit, the guard's and the stub's
logs, the end-to-end results and kernel logs) as an artifact.

## Tier 2

The same backend jobs with `MODEL_SERVER=ollama`: Ollama
(`OLLAMA_VERSION`, 0.40.21) installed on the runner and served by the
job (the installer starts a systemd service on some runner images: it
is stopped first) with `OLLAMA_NO_CLOUD=1` and a default context of
16,384 tokens (`OLLAMA_CONTEXT_LENGTH`: the backend LLM's calls carry
no `num_ctx`, and Ollama truncates a longer prompt silently, known
issue 60); the model and `nomic-embed-text` pulled (cached from `main`
and the feature branch); two users per method, kernel and replicated
(`AIOS_CI_TRIALS=2`); the contract and pipeline tests on the real
embedder. With a real model, extraction may lose facts or copy a value
into another row, so the end-to-end test (`AIOS_CI_TIER=2`) asserts
completion, no other agent's private row in a block, no row across
users, the privacy probes, and forget completeness (no revoked row
left, no deletion probe finding its value in its block) for every
statement the backend stored; a revoked row or a deletion probe of a
statement the backend stored no row for (`writes_without_fact`) is not
asserted but recorded, as a warning and in `excused.json` beside the
results: the kernel forgets a fact by the values its stored statements
name (known issue 59). No score is asserted. The step summary records the Ollama version and each
job's test duration; the result files are uploaded as artifacts.

**The model** is the smallest Qwen 2.5 that passes the Subtask 6
extraction check under this subtask's criterion: no write stores
nothing and no `add` raises (Subtask 6 itself set no pass mark; it chose
gpt-4o, the only model that kept every fact). Only Qwen 2.5 was tried:
its template names tools, which Mem0's LiteLLM LLM requires (above).
The check: Cerebrum
`results/native_extraction_check/check_ollama.py`, an Ollama-only
adaptation of `check.py` (the same 20 writer outputs, renderer and
Mem0 configuration; Mem0's own `ollama` LLM client at temperature 0.1,
where Tier 2 runs Mem0 through LiteLLM at temperature 0 with a seed),
run 2026-12-06 on the Mac (Ollama 0.40.16, Mem0 2.0.2), report
`report_qwen2.5-0.5b_qwen2.5-1.5b.json` beside it. "Errors" counts
exceptions from `add`; an extraction Mem0 could not parse shows as a
write that stored nothing.

| Model | Input | Stored nothing | Rows | Profile | Task | Errors |
|---|---|---:|---:|---:|---:|---:|
| qwen2.5:0.5b | JSON | 5 / 20 | 3.6 | 0.54 | 0.62 | 1 |
| qwen2.5:0.5b | natural language | 14 / 20 | 1.4 | 0.19 | 0.34 | 0 |
| qwen2.5:1.5b | JSON | 0 / 20 | 1.6 | 0.93 | 0.99 | 0 |
| qwen2.5:1.5b | natural language | 0 / 20 | 1.4 | 0.91 | 0.84 | 0 |

So Tier 2 runs **qwen2.5:1.5b** (the workflow's default `model`
input).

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

`pin.py` refuses a sibling with tracked changes and a HEAD that is not
on `origin`'s `main` or a `feature/*` branch (after `fetch --prune`):
CI could not fetch it, or GitHub could collect it with a deleted
branch. A change both repositories need at once cannot be pinned both
ways in one push: push one side, pin it from the other, push that, and
then repin the first; the first side's CI runs against the old pin
until then. The pins name the forks (RyamL1221/*): a pull request into
agiresearch's repositories checks the other side out from the fork,
which must stay public, and a squash merge upstream changes the commits
a pin names.

AIOS's CI runs Cerebrum's harness (the end-to-end test) but not
Cerebrum's suite: an AIOS change that breaks Cerebrum's suite shows in
Cerebrum's CI once its pin moves.

## The venvs

`scripts/ci/setup_venvs.sh` builds both venvs from their
`requirements-lock.txt` with `--no-deps`, then installs the Cerebrum
checkout into AIOS's venv (a plain copy, DEV_STATUS rule 4) and the
Cerebrum and AIOS checkouts into Cerebrum's (editable). On Linux torch
comes from PyTorch's CPU index at each lock's version (AIOS
`2.11.0+cpu`, Cerebrum `2.15.0+cpu`): the PyPI wheel needs CUDA
packages the locks, frozen on macOS, do not hold. Both lock tests read
torch's `+cpu` label, and no other local label, as a build of the
locked release. A venv the script did not build (no `.lock-sha256`
marker, such as the development machine's) is replaced only with
`SETUP_VENVS_REBUILD=1`.

CI caches the built venvs (not pip's cache), keyed by the runner image,
the Python version, both locks and the setup script, and saves them
only from `main` and the feature branch: every branch and pull request
can restore those (a branch reads its own and the default branch's
caches; a `ci/**` branch reads only `main`'s, so it builds its own
until `main` has one).

## Running a job locally

In a Linux container (Docker needed):

    bash scripts/ci/local.sh bash -c 'bash AIOS/scripts/ci/setup_venvs.sh both && bash AIOS/scripts/ci/backend_job.sh inhouse'
    bash scripts/ci/local.sh --neo4j bash -c 'bash AIOS/scripts/ci/setup_venvs.sh both && bash AIOS/scripts/ci/backend_job.sh graphiti'
    bash scripts/ci/local.sh bash -c 'bash AIOS/scripts/ci/setup_venvs.sh both && bash AIOS/scripts/ci/unit_job.sh cerebrum'

`local.sh` copies both checkouts as git lists them (never `.env` or
`config.yaml`) into a Docker volume (`aios-ci-work`, which keeps the
venvs between runs; `docker volume rm aios-ci-work` starts over), runs
the command there with `CI_LOCAL=1`, and leaves the jobs' output in this
checkout's `ci-out/`. `--neo4j` starts a fresh Neo4j beside it on the
same network. It is a rehearsal, not a replay: it runs the working
trees as they are, uncommitted edits included, and Cerebrum as checked
out beside AIOS rather than at the pin.

On the development machine itself (with Ollama on port 11434, the stub
cannot take it): the unit suites as before, and the backend tests on
the real embedder and the local Neo4j,

    .venv/bin/python -m pytest tests/modules/memory/test_pipeline_backends.py tests/modules/memory/test_provider_contract.py

The end-to-end test runs only with `AIOS_CI_E2E=1`: leave it to CI or
`local.sh`.

## Known failures

Every test that failed or errored in the suites before Subtask 20d,
and what was done with it (DEV_STATUS, Subtask 20d, has the commits):

| Test | Was | Now |
|---|---|---|
| AIOS `test_memory.py` (10 tests) | failed at collection (`read_memory` was renamed `get_memory`); the suites left it out with `--ignore` | import fixed; needs a live kernel on :8000: skipped unless `AIOS_LIVE_KERNEL_TESTS=1`; `test_2_create_agentic_memory` is an expected failure against a default kernel (G9 refuses `add_agentic_memory` unless `memory.agentic_memory`) |
| AIOS `test_mem0_provider.py` (7 errors) | a hand-run script whose functions take arguments pytest read as fixtures | `__test__ = False`: not collected; the contract tests cover its add, get, search, update and delete on Mem0, not its persistence across a restart |
| Cerebrum `test_benchmark_orchestrator.py` (2), `test_kernel_shared_preservation.py` (3) | the fake `AgentPipeline.__init__` lacked `assistant_llms` | fixed |
| Cerebrum `test_unified_trial_data_props.py` (4) | the fake `MethodPipeline.__init__` lacked `assistant_llms` and `kernel_sessions`, and they patched `HybridJudge`, which the orchestrator no longer builds | fixed: they patch `make_judge` |
| Cerebrum `test_kernel_private_unit.py` (4) | test the local-Mem0 `kernel_private` path, removed before Subtask 9 | `xfail(strict=True)` with that reason |
| Cerebrum `test_write_barrier_bug_condition.py` (5) | explorations of the pre-barrier race against a simulator defined in the file, with no barrier by design: they must fail, pin nothing, and two can pass under a scheduling stall | `__test__ = False`: not collected |
| Cerebrum `test_kernel_write_barrier_bug_condition.py::test_e_hypothesis_property` | the same exploration on a virtual clock (deterministic) | `xfail(strict=True)` with that reason |
| Cerebrum `run-single-agent/test_ollama.py` (2 errors) | download agents from the public agent hub and run them on a kernel with qwen2.5:7b | marked `online` and `live_kernel` (run with `CEREBRUM_ONLINE_TESTS=1` and `CEREBRUM_LIVE_KERNEL_TESTS=1`) |
| Known issue 35: Cerebrum `test_summary_props.py` (2), and timing under load | Hypothesis's 200 ms deadline; the barrier timing tests' margins | Hypothesis has no deadline in either suite (a profile in each conftest: speed, not correctness); AIOS `test_disjoint_user_retrieval_is_not_delayed` allows 1 s against the 5 s timeout a regression waits (the test asserts it is over 2 s); Cerebrum's bounded wait has a 400 ms timeout and a 560 ms bound below 1-2 s writes, determinism a 1 s timeout over latencies of at most 400 ms |

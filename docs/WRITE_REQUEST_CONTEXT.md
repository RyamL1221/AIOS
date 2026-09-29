# Write-Request Context: model + trial_id on every memory write

Subtask 4. Every memory write now carries the run's model
(`llm_core`) and the current `trial_id` — including harness ProfileAgent/
TaskAgent writes, ConversationExtractor writes (inside their daemon
thread), and native Mem0 extraction. This lets per-model thresholds
apply to **all** writes (not just chat) and attributes extraction tokens
to trials. It also greens the memory test suite (no `--ignore`) and makes
one Cerebrum SDK authoritative.

**This subtask intentionally changes behavior for the tuned and adaptive
conditions** — see §4.

---

## 1. Write-path trace (before this subtask)

| Path | Where trial_id / model was available | Where it was lost |
|---|---|---|
| Harness **ProfileAgent / TaskAgent** `create_memory` | The harness knew the run's model (`assistant_llms`) and `trial_id`, but set them only on `assistant_agent` (`pipeline.py`), not on the profile/task agents | `create_memory(agent_name, content, metadata, base_url)` (`cerebrum/memory/apis.py`) carried neither; the `MemoryQuery.params` reaching `MemoryManager.address_request` had no `llm_core`/`trial_id` |
| HTTP → kernel | `runtime/launch.py` `QueryRequest` threads `user_id`/`trial_id` onto `LLMQuery` for **chat**, but a `MemoryQuery` write goes straight through `/query` → `execute_request` → `execute_memory_syscall` with only its own `params` | n/a (memory writes never had a request-envelope model) |
| Model resolution | `MemoryManager._latest_llm_core` is set ONLY by `sync_llm_from_query` (`manager.py`), which is called ONLY on chat `LLMQuery` in `SyscallExecutor.execute_request` (`syscall.py`) | A profile/task **`MemoryQuery`** write never triggers `sync_llm_from_query`, so `_latest_llm_core` stays `"unknown"` → the novelty gate keyed on `unknown` → the **default** threshold (0.7), never the model's tuned value (e.g. qwen 0.6) |
| **ConversationExtractor** | `execute_request` had `resolved_user_id`; the chat query had the model + `_request_trial_id` | `extract_async` was spawned with only `user_id`; ContextVars do **not** cross into its daemon thread, so trial_id/model were unavailable inside `_store_conversation` |
| **Native** `client.add(infer=True)` | The note metadata could carry `trial_id` | Nothing set it on profile/task/conversation writes, so `capture_extraction_usage(trial_id)` saw `trial_id=None` (Subtask 3 finding) |
| **Retrieval before any chat** | The harness knew the model | The audit query (`pipeline._audit_shared_memories`, `retrieve_memory`) and the diagnostic `search_memories` ran BEFORE any chat LLM call, so `_latest_llm_core` was still `"unknown"` → the retrieve gate resolved the **default** threshold (the "default-0.7 retrieval line" seen in the tuned pilot) |

## 2. Design

**Kernel — resolution order** (`MemoryManager._resolve_llm_core(query)`,
`manager.py`), used for BOTH static and adaptive threshold lookup and the
bandit context vector:

1. `query.params["llm_core"]` (or `params["metadata"]["llm_core"]`) — the
   run's model-under-test carried on the request. This is what lets
   profile/task/audit ops resolve the real model.
2. `self._latest_llm_core` — the last model synced from a chat query
   (unchanged; still authoritative for the assistant + conversation path).
3. `"unknown"` — with a WARNING logged **at most once per `user_id`**
   (`_llm_core_warned_users` set), so a run missing the identifier is
   visible without log spam.

Routed through `_resolve_llm_core`: `_novelty_gate_admits` (adaptive add
gate), `_static_novelty_gate_admits` (static add gate; now takes
`query`), and `_retrieval_context` (both retrieve gates). `trial_id` is
read by the existing `_extract_trial_id` (params or metadata).

**Cerebrum (harness) — identifiers only, no memory logic:**
- `pipeline.py` derives `self._run_model` (bare model name, e.g.
  `qwen2.5:7b`) from `assistant_llms`, and sets `profile_agent.trial_id`
  / `profile_agent.llm_core` and `task_agent.trial_id` /
  `task_agent.llm_core` (same pattern as `assistant_agent.trial_id`).
- `ProfileAgent` / `TaskAgent` `_upsert_*` pass `trial_id` + `llm_core`
  into their `create_memory` via `build_memory_metadata(**extra)`.
- The audit query (`_audit_shared_memories`) adds `llm_core` to its
  `retrieve_memory` params; the diagnostic `search_memories` passes the
  new optional `llm_core=` kwarg.
- SDK: `search_memories` gained an optional keyword-only `llm_core` that
  injects `params["llm_core"]` (backward-compatible; `None` = old
  behavior). `create_memory` is unchanged — the harness passes
  `llm_core`/`trial_id` through `metadata`.

**ConversationExtractor** (`conversation_extractor.py`): `extract_async`
and `_store_conversation` take explicit `trial_id` + `llm_core` args
(ContextVars don't cross threads) and put them on the `add_memory`
query's metadata. `syscall.py` passes the chat request's
`_request_trial_id` and the query's primary model into `extract_async`.

**Native extraction attribution**: the native add path already opens
`capture_extraction_usage(meta["trial_id"])` around `client.add`
(Subtask 3); now that profile/task/conversation writes carry `trial_id`
in metadata, the `MEM0_EXTRACTION_USAGE` line carries the real trial_id.

## 3. Behavior changes (stated explicitly)

- **tuned (`kernel_shared_tuned`, static gates):** profile and task
  writes now resolve the **run model's** static novelty threshold
  instead of the `default`. Concretely, with the shipped tuned config
  (qwen novelty override 0.6, default 0.7), a qwen run's profile/task
  writes are now gated at **0.6**, not 0.7. Live-verified:
  `static novelty gate: llm=qwen2.5:7b task=profile threshold=0.600`
  (was `llm=unknown ... threshold=0.700`). This makes more profile/task
  writes gate-eligible for rejection than before (0.6 is stricter than
  0.7 for the admit-iff-`max_sim < T` rule).
- **adaptive (`kernel_shared_adaptive`, LinUCB):** the bandit's **context
  vector** for profile and task writes changes meaning — it now encodes
  the real `(llm_core, task_type)` (e.g. `(qwen, profile)`) instead of
  `(unknown, profile)`. So per-model novelty-threshold learning now
  applies to profile/task writes; previously all such writes shared the
  `unknown` context bucket. Reward attribution and arm selection for
  those writes therefore shift to the per-model context.
- **conversation writes:** already carried the synced model via
  `_latest_llm_core` (chat path); now they *also* carry an explicit
  `llm_core`/`trial_id` from the originating request, so their gate
  context and native-extraction attribution are correct even when the
  synced value is stale.
- **retrieval before chat (audit/diagnostic):** now resolves the run
  model when the harness passes `llm_core`, so those gate decisions use
  the model's threshold instead of the default. (These retrievals are
  benchmark instrumentation, `record_decisions=False`, so this changes
  the *filtering* they observe, not any reward.)
- **frozen baseline (`kernel_shared`, both gates off) and native mode:**
  **no behavior change** — no gate runs, so the resolved model is
  unused. The **injector golden test passes unchanged**, confirming the
  chat-injection path is byte-identical.
- **fallback:** a gated op with no resolvable model still falls back to
  `"unknown"` (old behavior) and logs one WARNING per user_id.

## 4. Cerebrum SDK resolution (one authoritative source)

**Problem.** `cerebrum` is a **namespace package** (no `__init__.py`) and
existed as TWO divergent copies: the AIOS `.venv` site-packages copy
(installed from git commit `534c6c4`) and the local `Cerebrum/` checkout.
Which one imported **differed by cwd** (namespace-package + `sys.path[0]`
= cwd):

- **Before — from AIOS repo cwd:** `.venv/.../cerebrum/memory/apis.py`
  (venv copy; had `search_memories_raw`, did NOT have `read_memory`).
- **Before — from Cerebrum repo cwd:** `Cerebrum/cerebrum/memory/apis.py`
  (local checkout shadows the venv copy).

So AIOS tests used the stale venv copy while the harness used the local
checkout — the "differs by invocation" bug.

**Fix.** Plain (non-editable) install of the local checkout into the
venv: `pip install ../Cerebrum --no-deps --force-reinstall`. (A hatchling
*editable* install was attempted first but its generated `.pth` did not
load — the iCloud path contains spaces and a leftover empty `cerebrum/`
stub dir shadowed it; the plain install is robust.) A leftover
site-packages `cerebrum/` stub from the old install was removed.

- **After — both cwds** resolve to the same code: site-packages
  `cerebrum` is now a copy of the local checkout (has
  `search_memories_raw`; the harness-cwd path still shadows with the
  identical local source). **Caveat:** because it is a *copy*, edits to
  the local Cerebrum SDK must be re-installed
  (`pip install ../Cerebrum --no-deps --force-reinstall`) for AIOS-cwd
  tests to see them; harness runs (Cerebrum cwd) pick up edits directly.
- `read_memory` exists in **neither** version (removed from the SDK); the
  legacy `test_memory.py` that imports it is skip-marked (see §5).

## 5. Test-suite results

`pytest tests/modules/memory/` — **398 passed, 24 skipped, 0 failures,
0 errors, NO `--ignore` / `--deselect`.** Every skip is explicitly marked
with a reason:

- **Fixed (were failing):** `test_user_id_scoping_integration.py` and
  `test_user_id_scoping_preservation.py` — their `MockMemoryManager`
  lacked `address_request`, which the ConversationExtractor Route B path
  now calls. Added a minimal Route B stand-in (build MemoryNote from the
  query, delegate to `provider.add_memory`, register user_id) + a
  `_register_user_id` on the preservation mock.
- **Skip-marked (standalone live-service scripts, not pytest tests):**
  `test_mem0_provider.py` and `test_zep_provider.py` — chained
  `test_*(manager, ...)` helpers driven by `main()` (needed a `manager`
  fixture that never existed), requiring live Ollama / Zep Cloud.
  Module-level `pytest.mark.skip` with a run-directly note.
- **Skip-marked (legacy):** `test_memory.py` — imports the removed SDK
  function `read_memory` and hits a live kernel at `:8000`. Guarded
  import + `pytest.mark.skip` with a "port to `get_memory`" reason.
- **New:** `test_write_request_context.py` (8 tests) — `_resolve_llm_core`
  order incl. once-per-user WARNING; adaptive novelty gate uses the
  request `llm_core` in its context vector; static novelty gate resolves
  the model override (qwen 0.6 rejects `max_sim=0.65` while default 0.7
  admits); ConversationExtractor carries trial_id+model onto the write;
  native capture scope carries the write's trial_id.
- The **injector golden test passes unchanged** (3 tests).

## 6. Live verification

Scratch users; config restored byte-identical afterward; scratch
collections dropped; logs preserved.

- **tuned** (static on, adaptive off, qwen, 1 user × 2 interactions) —
  log `kernel.log.st4_tuned_check_*`:
  ```
  static novelty gate: llm=qwen2.5:7b task=profile      threshold=0.600 ...
  static novelty gate: llm=qwen2.5:7b task=task_context threshold=0.600 ...
  static novelty gate: llm=qwen2.5:7b task=conversation threshold=0.600 ...
  ```
  Profile and task writes show `llm=qwen2.5:7b` and the qwen tuned
  threshold **0.600**, not `unknown` / 0.7. ✅
- **native** (gates off, qwen extraction, 1 user × 2 interactions) —
  log `kernel.log.st4_native_check_*`:
  ```
  MEM0_EXTRACTION_USAGE trial_id=0 prompt=2050 ... estimated=False   (×3)
  MEM0_EXTRACTION_USAGE trial_id=1 prompt=2050 ... estimated=False   (×2)
  ```
  Extraction usage carries **non-None trial_id** values matching the
  harness trial indices (0 and 1). ✅

## 7. Ollama token-reporting findings (measured; decision deferred to Subtask 7)

Measured with qwen2.5:7b via Ollama. **Record only.**

**(a) Native extraction adds** (`add(infer=True)`, exact usage,
`estimated=False`): the reported **prompt** tokens are **flat at 2050 on
every call**, while a fixed tiktoken (`cl100k_base`) count of the actual
prompt is ~7741 → ~7811 and GROWS with store size:

| add | reported prompt | reported completion | fixed-tiktoken(actual prompt) |
|---|---|---|---|
| 1 | 2050 | 27 | 7741 |
| 2 | 2050 | 75 | 7767 |
| 3 | 2050 | 60 | 7811 |

**Finding:** this is NOT prefix caching (a cache would DROP after call 1;
2050 is constant). 2050 ≈ Ollama's default context window (`num_ctx`
≈ 2048): Ollama truncates the prompt to `num_ctx` and reports/evaluates
only those tokens, so `prompt_eval_count` **under-reports** the true
~7.7K extraction prompt by ~3.8×. The captured count is exact for what
Ollama processed, but that is the truncated prompt, not the full one.

**(b) Assistant LiteLLM chat calls** (same 20-line memory-block prefix,
2 calls):

| chat | reported prompt_tokens | fixed-tiktoken(prompt) |
|---|---|---|
| 1 | 342 | 296 |
| 2 | 340 | 294 |

**Finding:** reported is ~15% ABOVE the cl100k tiktoken count (qwen's
tokenizer + chat template overhead), and stable across the two calls
(no prefix-cache drop; the prompt was under `num_ctx` so no truncation).

**Implication for accounting (Subtask 7 owns the decision):** Ollama's
reported prompt tokens are trustworthy only when the prompt fits inside
`num_ctx`; for the ~7.7K extraction prompt they are truncated to ~2048
and thus a floor, not the true cost. A fixed-tokenizer count of the
actual prompt is the more faithful measure of extraction prompt size.

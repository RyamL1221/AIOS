# Run-Scoped Episode Log + Per-Source Token Accounting (Subtask 8)

The episode log is an append-only, event-sourced JSONL record of
everything the learner and the evaluation need about each trial, written
to `logs/episodes/<run_id>.jsonl` — SEPARATE from `kernel.log` (which is
overwritten on restart). One line per event; because events for a trial
arrive at different times (the write happens on add, the injection +
response mid-request, the reward after judging), records are NOT
assembled at write time — a downstream fold (`scripts/episodes.py`)
reconstructs per-trial rows from the event stream.

Implementation: `aios/memory/learner/episodes.py` (`EpisodeLogger`,
`count_tokens`, `get_episode_logger`). Nothing about gate decisions or
injected content changes; both golden equivalence tests pass unchanged
and no new lines appear in the Python log output they capture (see
"Golden-test safety" below).

## Configuration

```yaml
memory:
  episode_log:
    enabled: true          # default true
    dir: "logs/episodes"    # default logs/episodes (gitignored)
```

In sync across `config.yaml` and `config.yaml.example`. Missing block →
enabled with defaults.

## Event schema

Every event carries a common envelope: `event`, `ts` (epoch seconds),
`run_id`, `trial_id`, `user_id`, `llm_core`. The six event types and
their event-specific fields:

| event | emitted from | fields |
|-------|--------------|--------|
| `write` | `MemoryManager.address_request` add branch (reject + success sites) | `memory_type`, `gate` (`"novelty"`), `threshold`, `max_sim`, `decision` (`admit`/`reject`), `memory_id`, `content_tokens` (fixed-tokenizer), `extraction_tokens` (native mode only — see token convention). `max_sim` is the novelty probe's max similarity to existing memories and `threshold` the resolved gate threshold — both populated under STATIC and LinUCB (sourced from the probe result + `GateDecision.threshold`, not the policy-private handle); both `null` under `none`/`native` (no probe runs). |
| `retrieval` | `ContextInjector.inject` (after the retrieve gate) | `query_tokens`, `candidates` (each `{id, score, raw_cosine}` — `score` is the value the gate compared against, on the gate's scale), `kept_ids` (survivors of BOTH retrieve gates: similarity, then redundancy), `threshold` (the similarity threshold applied) and `redundancy_threshold` — both null when no retrieve gate ran (none / native); before Subtask 15 `threshold` was always null |
| `injection` | `ContextInjector.inject` (emitted EXACTLY ONCE per injector run — every path, including empty injections and gate-kept-nothing) | `injected` (each `{id, text}`; `[]` for an empty injection), `redundancy_drops`, `redundancy_pairwise`, `memory_block_text`, `memory_block_tokens` (fixed-tokenizer; `0` when empty). `redundancy_drops` = each `{dropped_id, kept_id, similarity}` for the pair that actually triggered the drop; `redundancy_pairwise` = `{a_id, b_id, similarity}` for every pair of injected (kept) memories. Both are `null` (NOT `[]`) when the redundancy gate did not run (mode `none`/`native`), so "not computed" is distinguishable from "gate ran, no pairs". |
| `response` | `SyscallExecutor.execute_request` chat path | `response_text`, `model`, `provider_prompt_tokens`, `provider_completion_tokens` (provider-reported; `null` when the backend reports none) |
| `reward` | `MemoryManager.report_reward` | `reward_value`, `judge_scores` (the three judge dimensions), `missing_facts` (empty until Subtask 10) |
| `store_count` | `MemoryManager.report_reward` | `stored_count` — raw stored memories for the user AFTER the trial, counted directly from the store via an UNGATED path (never gated retrieval). This is the memories-written metric. |

Later subtasks added to this schema: the `usage` event (Subtask 9, see
`USAGE_LABELER.md`), the `miss` event plus write `memory_text` and
retrieval candidate `text` (Subtask 11, see `MISS_ATTRIBUTION.md`), and
in Subtask 12 the write fields `fact_type`, `fields_changed`,
`nearest_memory_id`, `shadow_id`, `tier` and the `tier` event
(`{memory_id, action: promote|expire, reason, shadow_id}`), see
`WRITE_TIERS.md`.

`store_count` is deliberately ungated: it calls
`provider.count_user_memories(user_id)` (Mem0 override = a direct
`get_all` count; base default = a `retrieve_memory_raw` count), so a
retrieve gate that drops everything still reports the TRUE stored count.
The live check (below) confirms a trial whose writes were all
gate-rejected still reports the correct stored total.

### Follow-up refinements (write max_sim, always-injection, redundancy detail)

Three completeness fixes to the events above:

- **`write.max_sim` / `write.threshold` under every gating policy.** The
  novelty probe's `max_sim` is stashed on the decision
  (`GateDecision._probe_max_sim`) by `_novelty_gate_admits` and read by
  the write emitter alongside `GateDecision.threshold` (which both the
  static and LinUCB policies set). Previously only LinUCB populated these
  (they were read from the policy-private handle); now STATIC carries
  them too. `none`/`native` never run the probe, so both stay `null`.
- **An `injection` event is emitted on EVERY injector run.** All of
  `inject()`'s return paths that actually ran retrieval — the happy path
  AND every empty early-return (no candidates, all filtered by
  relevance / user-partition / sharing / token-budget, or the gate
  keeping nothing) — emit exactly one injection event (empty ones as
  `injected: []`, `memory_block_tokens: 0`). Only the `auto_inject`
  disabled path (the injector did not run) emits none. A single
  `_finish(...)` closure guards against double-emission.
- **Redundancy detail.** `_dedupe_by_redundancy_detailed` returns, in
  addition to the (unchanged) kept list, the per-drop triggering pair
  and the full pairwise cosine over survivors; the injector threads this
  to the injection event via a `detail_out` dict on
  `_apply_retrieval_policy`. When the redundancy gate did not run the
  event records `null` (not `[]`) for both, distinguishing "not
  computed" from "no pairs". Which memories are kept is unchanged.

### Reliability

Writes are thread-safe (one file handle + lock per `run_id`), flushed
per event, and NEVER raise into the request path — any failure is logged
at WARNING to the `episode_log` logger (NOT under the `aios.*` tree) and
swallowed. An in-process `subscribe(callback)` hook lets Subtask 12
consume events without another refactor (no subscribers in Subtask 8).

### Golden-test safety

The gate-policy golden harness captures every `logging.getLogger("aios")`
record. The episode logger therefore (a) writes events to JSONL, not to
the Python logger, and (b) uses the top-level `episode_log` logger name
(outside `aios.*`) for its own internal warnings. Additionally, every
emit site reads `getattr(self, "_episode_logger", None)` — managers built
via `__new__` (the golden harness) never set that attribute, so all
emissions are pure no-ops there. Result: gate/injector/manager log output
is byte-for-byte unchanged and both goldens pass untouched.

## run-id flow (end to end)

`run_id` mirrors the existing `trial_id` mechanism exactly:

1. **Harness** (`--run-id`): `run_evaluation.py` sets `self.run_id` and
   calls `pipeline.run_trial(..., run_id=self.run_id)`; `MethodPipeline`
   and `AgentPipeline` set `agent.run_id` on each agent.
2. **Agents**: thread `getattr(self, "run_id", None)` into
   `llm_chat(run_id=...)`, `create_memory` metadata (`_extra["run_id"]`),
   and `search_memories_raw(run_id=...)`.
3. **SDK**: `LLMQuery.run_id` is a real Pydantic field forwarded by
   `llm_chat`; `search_memories` / `search_memories_raw` carry it in
   `params["run_id"]`; `create_memory` carries it in `metadata`.
4. **HTTP boundary** (`runtime/launch.py`): `QueryRequest.run_id` field +
   promotion in `convert_query_data` + `query._request_run_id` private
   attr in the `/query` handler (mirrors `_request_trial_id`). The memory
   branch passes `params` through wholesale, so `params["run_id"]`
   survives.
5. **Syscall** (`aios/syscall/syscall.py`): reads
   `getattr(query, "_request_run_id", None)` → `inject(run_id=...)`
   before the LLM call and `extract_async(run_id=...)` after (explicit
   arg — ContextVars do not cross the extractor daemon thread).
6. **Injector**: `inject(run_id=...)` → `mem_query.params["run_id"]`.
7. **Extractor**: `extract_async`/`_store_conversation(run_id=...)` →
   `metadata["run_id"]`.
8. **Manager**: `_extract_run_id(query)` (mirrors `_extract_trial_id`)
   reads `params["run_id"]` then `params["metadata"]["run_id"]`; used
   ONLY to scope episode-log events (never affects a gate decision or
   reward attribution). The reward/store_count events read `run_id`
   (and `user_id`, `llm_core`, `judge_scores`) from `trial_metadata`.

**Fallback**: when a request carries no `run_id`, the episode logger
falls back to a kernel per-process run id (`kernel-<uuid12>`) and logs a
ONE-TIME WARNING. (This is distinct from the pre-existing narrow
`PolicyManager.run_id`, which is LinUCB-internal and not request-carried.)

## Token-accounting convention

Authoritative; later subtasks follow this (also stated in the
`episodes.py` module docstring).

- **PRIMARY = logical tokens**, counted with ONE fixed tokenizer
  (`tiktoken` `cl100k_base`, via `count_tokens`), applied to: the
  injected memory block, native Mem0 extraction prompts (the full prompt
  text), and any future kernel-side memory LLM calls (fact typing,
  consolidation, hot-set summarization). A single fixed tokenizer makes
  token cost comparable across models/providers.
- **SECONDARY = provider-reported usage** (prompt/completion/total as the
  backend reported), recorded ALONGSIDE the primary count for every call
  that has it (response provider usage; native extraction provider
  usage).
- **EXCLUDED from system cost**: the judge and harness-side synthetic
  data generation — those are EVALUATION costs, never counted here.

Native extraction tokens: the `write` event's `extraction_tokens`
carries `prompt_logical_tokens` (PRIMARY — fixed-tokenizer count of the
full extraction prompt, accumulated in
`aios/memory/mem0_extraction_tokens.py`) plus
`provider_prompt_tokens` / `provider_completion_tokens` /
`provider_total_tokens` / `call_count` / `estimated` (SECONDARY).

## Fold tool

`scripts/episodes.py` folds a run's event log into one summary row per
trial:

```bash
python scripts/episodes.py logs/episodes/<run_id>.jsonl
python scripts/episodes.py --run-id <run_id>     # resolves dir from config
python scripts/episodes.py <path> --json          # machine-readable
```

Columns: `trial`, `mem_written` (the store_count DELTA per user in trial
order — the memories-written metric), `injected`, `block_tokens`,
`extract_tokens` (native PRIMARY, summed over writes), `provider_tokens`
(response prompt+completion), `reward`, `response` (yes/no).

## Injection-log parser fix + investigation

The injection log line changed its user-id key from `user_id=` to
`resolved_user_id=` on **2026-06-27, AIOS commit `afc9727`**
("fix(memory): prevent agent name fallback for shared memory user_id").
Current line:
`Injected N memories (X own + Y shared) for agent=<a>, resolved_user_id=<uid>`.

Both injection-log parsers silently broke on that line (verified: AIOS
`parse_injection_line` returned `None`; Cerebrum `_DETAILED_PATTERN` /
`_SIMPLE_PATTERN` did not match). Fixed to accept BOTH
`resolved_user_id=` and legacy `user_id=`:

- `aios/memory/injection_log_parser.py`:
  `for agent=(.+?), (?:resolved_user_id|user_id)=(.+)`.
- `Cerebrum/benchmarks/shared_memory/kernel_log_parser.py`: both patterns
  use `(?:resolved_user_id|user_id)=`.

Both now extract entries from the real saved `kernel.log.s6_*` logs
(tests: AIOS `TestResolvedUserIdFormat`, Cerebrum
`TestResolvedUserIdFormat`).

**Callers:**
- AIOS parser: the module itself, its test, and `aios/memory/__init__.py`
  (re-export). NO production / result-producing caller.
- Cerebrum parser: `run_evaluation.py` `_cross_reference_kernel_logs`
  (`parse_injection_lines` → `kernel_log_counts` → upgrades
  `trial.retrieval_log.injection_status` to `kernel_confirmed_*`), and
  its test.

**Impact of the breakage (recorded):** since 2026-06-27,
`parse_injection_lines` returned an empty map on any run whose kernel log
used `resolved_user_id=`, so `kernel_count` was always 0 and the
cross-reference never upgraded `injection_status` to
`kernel_confirmed_audit_missed`. This affected the `injection_status`
DIAGNOSTIC annotation ONLY — judge scores and reward values do not use
the parser. Confirmed across all `results/` folders: `injection_status`
is only ever `audit_inferred`, `confirmed`, or `unknown` — NEVER
`kernel_confirmed_*`, exactly as the 0-match theory predicts. No reported
number depended on it.

**Affected result folders** (all `results/` dirs produced after
2026-06-27 — the cross-reference annotation was silently disabled for
each): `_aborted_selectbug`, `_rerunB_partial`, `_st2_scratch`,
`adaptive_report_v2`, `adaptive_report_v2_accum`, `baseline_report_v2`,
`clean_combined_pilot`, `clean_combined_pilot_rerun`, `dryrun5_adaptive`,
`gate_fix_pilot`, `gpt4o_kernel_shared`, `kernel_shared_adaptive_realscale`,
`kernel_shared_adaptive_rerun`, `kernel_shared_baseline_5trial`,
`llama_kernel_shared`, `llama_mem0_default`, `llama_naive_concat`,
`llama_vanilla_rag`, `qwen_kernel_shared`, `qwen_mem0_default`,
`qwen_naive_concat`, `qwen_vanilla_rag`, `s18d_v3_verify`,
`s24_p2c_optd_verify`, `session_pilot_3x12_gpt`, `session_pilot_5x4`,
`session_pilot_5x4_gpt`, `st6_fixverify`, `st6_verify`,
`subtask4_2x10_clean`, `subtask4_fresh_1x15`, `threshold_search_full`,
`tuned_report_v2`. (Only the `injection_status` field in each is
affected; nothing else.)

## Similarity distributions for decision (g) — measure-only

Extracted read-only from saved logs (`kernel.log.s6_*`,
`kernel.log.st4_*`, `kernel_s18d_gatetrace_*`, `kernel_s24_gatetrace_*`).

**NOVELTY max_sim (write gate; novelty/retriever embedding cosine scale)**
— source `novelty gate: llm=<m> ... max_sim=<v>`:

| model | n | min | p10 | p25 | p50 | p75 | p90 | max |
|-------|---|-----|-----|-----|-----|-----|-----|-----|
| gpt-4o | 322 | 0.000 | 0.747 | 0.828 | 0.929 | 1.000 | 1.000 | 1.000 |
| qwen2.5:7b | 12 | 0.000 | 0.052 | 0.527 | 0.656 | 0.961 | 0.973 | 1.000 |
| unknown | 6 | 0.000 | 0.000 | 0.000 | 0.251 | 0.521 | 0.535 | 0.542 |

gpt-4o novelty max_sim skews HIGH (p50 0.93, p75+ saturate to 1.0) — many
near-duplicate write candidates.

**RETRIEVE query similarity (retrieve gate scale)** — source
`GATE_TRACE ... sim_candidate ... similarity=<v>`:

| model | n | min | p10 | p25 | p50 | p75 | p90 | max |
|-------|---|-----|-----|-----|-----|-----|-----|-----|
| gpt-4o | 745 | 0.452 | 0.465 | 0.470 | 0.511 | 0.578 | 0.599 | 0.683 |
| qwen2.5:7b | 8 | 0.467 | 0.476 | 0.488 | 0.496 | 0.540 | 0.594 | 0.594 |
| unknown | 16 | 0.479 | 0.479 | 0.484 | 0.517 | 0.536 | 0.584 | 0.588 |

Retrieve query similarity is TIGHTLY clustered ~0.45–0.68 (gpt-4o, p50
~0.51, p90 ~0.60) — the band a retrieve `similarity_threshold` grid must
cover; a 0.7+ floor would drop everything (matches the
`FILTER_TO_HARNESS_DROP_TRACE` finding).

**MiniLM PAIRWISE redundancy cosine — NOT LOGGED.** No saved log records
raw pairwise MiniLM cosine values among retrieved candidates (only
`redundancy_threshold=<t> kept N/M` post-gate counts). Unavailable (n=0)
from saved logs.

**calib limitation.** `policy_pilot.py --mode calib` reports SIMILARITY
with **n=1** (per-user scoping → each query matches only that user's lone
profile). It uses the PRODUCTION in-house provider (ChromaDB +
all-MiniLM, real gate scale) but NOT the mem0 provider used in the real
benchmark runs, and its synthetic per-user set does not reproduce
multi-candidate retrieval. So calib similarity is NOT usable for grid
choice; the gpt-4o retrieve figures (n=745) are the trustworthy source.

**Small-n caveat.** Trust gpt-4o novelty (n=322) + retrieve (n=745). Do
NOT trust as standalone: qwen novelty (n=12) / retrieve (n=8), unknown
buckets, calib (n=1). No llama3.1:8b gate traces exist in the saved logs.

## Live-check evidence

Two scratch runs (1 user × 2 interactions, explicit `--run-id`, qwen
assistant+judge). Config backed up and restored byte-identical
afterward; scratch collections/results/logs cleaned.

**TUNED** (`kernel_shared_tuned`, `gate_policy.mode=static`, qwen
overrides, `mem0.mode=kernel`): events per trial = write, retrieval,
response, reward, store_count (NO injection — the tuned qwen retrieve
gate `similarity=0.9` kept 0/N). `store_count=3` matched a direct Chroma
count of 3. Trial 0 admitted 3 writes; trial 1's 3 writes were all
gate-REJECTED as near-duplicates, yet `store_count` still correctly
reported 3 — proving store_count is STORED, not post-gate. `mem_written`
delta = 3 then 0. Kernel mode → `extract_tokens=0` (correct).

**NATIVE** (`kernel_shared`, `mem0.mode=native`, gate none): ALL SIX
events per trial. `store_count`=12 (trial 1) matched a direct Chroma
count of 12. Native extraction tokens appear as a separate source
(per-write `prompt_logical_tokens` ~7771–8700 PRIMARY + provider usage
SECONDARY; folded `extract_tokens` 24181 / 25175 per trial). Injected-
block tokens NONZERO where injection happened (205 with 7 injected; 332
with 11 injected).

Two harness bugs were found and fixed during the live check (committed
Cerebrum `3e9c36e`): `MethodPipeline.run_trial` did not accept `run_id`
(only the inner `AgentPipeline` did); and the reward/store_count
`user_id` must be the METHOD-SCOPED id (`{base}__{method}`), not the bare
base, or `store_count` counts an empty base collection. The follow-up
then made `MethodPipeline` REPORT the scoped id it actually used
(`PipelineResult.scoped_user_id`) and had `run_evaluation` use that value
verbatim in the reward metadata instead of reconstructing it (committed
Cerebrum `1326c44`, `refactor(harness): use pipeline-reported scoped
user id`).

### Follow-up live check (tuned + LinUCB, qwen, 1 user × 2 interactions)

Repeated for the write-`max_sim`, always-injection, and redundancy-detail
fixes:

- **TUNED** (`kernel_shared_tuned`, static, qwen): every trial had all six
  events including an `injection` event; write events carried the probe
  `max_sim` under the static policy (admits ~0.0/0.53/0.60 at threshold
  0.6; rejects ~0.76–0.96) — previously null under static. The tuned qwen
  retrieve gate (sim 0.9) kept nothing, so injections were empty with
  `redundancy_drops: []` / `redundancy_pairwise: []` (gate ran, no
  survivors → `[]`, not null).
- **LinUCB** (`kernel_shared_adaptive`, qwen): every trial had an
  `injection` event with one injected memory; write events carried probe
  `max_sim` + the bandit-selected `threshold`; the injection events
  carried real `redundancy_drops` with the triggering pair
  (`{dropped_id, kept_id, similarity≈0.45}`), with `redundancy_pairwise`
  `[]` because only one memory survived (no pairs).

Config was backed up, restored byte-identical, and the scratch ChromaDB
collections / episode logs / result dirs were dropped.

## Known-broken tooling

Two in-process verification scripts remain known-broken (they access
pre-Subtask-6 internal APIs) and are intentionally NOT fixed:
`scripts/verify_mem0_reward_attribution.py`,
`scripts/verify_policy_trial_log.py`. See `docs/LEARNER_STORE.md` for the
full note.

## Related files

- `aios/memory/learner/episodes.py` — `EpisodeLogger`, `count_tokens`,
  `get_episode_logger`, `subscribe`.
- `scripts/episodes.py` — per-trial fold tool.
- `aios/memory/manager.py` — write / reward / store_count emissions,
  `_extract_run_id`, `count_user_memories` call for store_count.
- `aios/memory/context_injector.py` — retrieval / injection emissions,
  `run_id` threading.
- `aios/memory/conversation_extractor.py` — `run_id` into the daemon
  thread's write metadata.
- `aios/syscall/syscall.py` — response emission, `run_id` read + thread.
- `aios/memory/mem0_extraction_tokens.py` — native extraction PRIMARY
  (`prompt_logical_tokens`) + secondary usage capture.
- `aios/memory/providers/base.py` / `mem0.py` — `count_user_memories`
  (ungated store count).
- `aios/memory/injection_log_parser.py` +
  `Cerebrum/benchmarks/shared_memory/kernel_log_parser.py` — parser fix.
- Tests: `tests/modules/memory/test_episode_log.py`,
  `tests/modules/memory/test_injection_log_parser.py`,
  `Cerebrum/tests/agents/test_kernel_log_parser.py`.

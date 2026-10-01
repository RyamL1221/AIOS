# Self-Improving Memory — Development Status

Branch: `feature/self-improving-memory`. Subtasks land as commits (and, from
Subtask 10 on, a `subtask-N` git tag on the final commit of each subtask).

## Subtask progression

| Subtask | Summary | Status |
|---------|---------|--------|
| 6 | Single pluggable `GatePolicy` selector (`memory.gate_policy.mode`: none/static/linucb/learner); behavior-preserving refactor proven by a byte-identical golden across all four modes. | done |
| 7 | Persistent SQLite `LearnerStore` sidecar (`aios/memory/learner/store.py`) — 5 namespace-scoped tables, WAL, schema-versioned, atomic `apply_episode`. NOT wired into any request path. | done |
| 8 | Run-scoped append-only JSONL episode log (`aios/memory/learner/episodes.py`) — one line per event (write / retrieval / injection / response / reward / store_count), `run_id`-scoped, fixed-tiktoken token convention. Off the request path. | done |
| 9 | Answer-to-memory **usage labeler** (`aios/memory/learner/usage.py`) — post-response observer labelling whether each injected memory was used (semantic MiniLM cosine OR distinctive-token lexical overlap); emits a `usage` episode event. Off the request path; never changes prompts/responses/gates. | done |
| 10 | **Held-out usage-labeler validation + gate re-search grids.** Dropped the invalid hard negatives, moved to a 70/30 held-out protocol (choose thresholds on train, report on test), added FPR/FNR learner noise estimates, recorded the decision (g) re-search grids, and investigated two dataset issues. | done |

## Subtask 10 outcome

Supersedes the earlier non-held-out pass. **Hard negatives were dropped**
(invalid in gates-off data — see Known issue 1), leaving 664 pairs
(349 positive + 315 different-user controls). Pairs are split **70/30
stratified by (model, memory_type), seed 20**; thresholds are chosen on
the 70% train split and all metrics are read on the held-out 30% test
split (n = 200).

- **Thresholds re-chosen: `usage_labeler` = `semantic 0.70 / lexical 0.35`**
  (was the base-rate-trivial `0.20 / 0.10`), by max balanced accuracy on
  the train split (train bal acc 0.843).
- **Held-out test metrics vs construction truth:** ROC AUC 0.851,
  balanced accuracy **0.826**, precision 0.763, recall 0.971,
  specificity 0.680, **FPR 0.320 / FNR 0.029**, κ 0.657. Reliable
  per-model rows: gpt-4o (bal acc 0.841, κ 0.683), qwen2.5:7b (0.817,
  κ 0.629). llama3.1:8b marked **insufficient negatives** (1 in test).
- **Judge-bias check:** the GPT-5.4 judge (lenient prompt) marked
  **33.0%** (104/315) of provably-unusable different-user controls as
  "used", so construction labels are authoritative for negatives — and
  the positive labels, which also come from this judge, are noisy.
- **Learner noise estimates (per memory_type FPR/FNR, construction):**
  conversation 0.24/0.04, profile 0.19/0.06, task_context **0.46**/0.02.
- **Blind spots:** `task_context` over-fires (FPR 0.46, weakest vs
  construction); profile recall 0.571 is weakest vs the judge's own
  labels (tone/style used-without-surface-overlap).
- **Decision (g) — RESOLVED.** Per-gate re-search grids recorded in
  `docs/USAGE_LABELER.md` (replacing the earlier gap-only proposal):
  - Similarity (keep iff `sim ≥ T`): gpt-4o {0.0, 0.47, 0.50, 0.53,
    0.58}; qwen {0.0, 0.48, 0.51, 0.53, 0.57}; llama {0.0, 0.47, 0.48,
    0.50, 0.53}.
  - Novelty (admit iff `max_sim < T`): gpt-4o {0.88, 0.92, 0.95, 0.99,
    1.01}; qwen {0.86, 0.94, 0.96, 0.99, 1.01}; llama {0.78, 0.83, 0.87,
    0.99, 1.01}.
  - Redundancy (drop iff `cos > T`), all models: {0.50, 0.80, 0.90,
    0.99, 1.01}.
  - The `1.01` and `0.0` anchors are **accepted** by both the AIOS
    config loader (`resolve_threshold` / `normalize_gate_config`, which
    range-check nothing beyond rejecting `bool`) and the Cerebrum
    tuned-search runner (`CandidateConfig`, which validates only the
    gate name) — verified, no values rejected, no validation rules
    changed.

Full write-up: `docs/USAGE_LABELER.md`. Grids are **proposals only** —
not applied to any gate.

## Known issues (investigated, record-only — no fixes applied)

### 1. Profile/task/conversation memories are re-created, not updated, every interaction

The Cerebrum `ProfileAgent._upsert_profile_memory` (and `TaskAgent`'s
equivalent) extract their memory, then `search_memories_raw`
(gate-bypassing `retrieve_memory_raw`) for an existing same-`memory_type`
record; on a match they `update_memory`, else `create_memory`. In every
gates-off data run the **create branch fires every interaction**: each
write gets a new distinct `memory_id` (profile_writes == distinct ids,
5→5 / 8→8), the update branch never fires. The memories ARE stored with
the correct `memory_type` metadata (e.g. 15 = 5+5+5 in the gpt-4o gates-off
collection) and are retrievable after the fact, so the search path is
structurally correct and gate-bypassing (not the already-fixed strict-gate
cause) — the write-time existence check simply returns no match at the
moment the agent searches (ProfileAgent runs first per trial; likely a
Mem0 commit-visibility / raw-`get_all` surfacing gap). Per-user, all
writes of a type are **exact textual duplicates** (distinct text = 1),
which is why novelty `max_sim` saturates at 1.0. Exact-duplicate extra
copies per user = N−1 per memory_type (N = interactions). The exact
internal mechanism needs live instrumentation; recorded only, no fix.

### 2. Synthetic data is non-reproducible (temp 1.0, no seed) and the profile is fixed per session

Synthetic trial data is generated by `benchmarks/shared_memory/synth.py`
through the kernel, using the **same model under test** (the
`--assistant-model`) at **temperature 1.0 with no seed** (confirmed in
`kernel.log`: generator calls carry `temperature: 1.0`). It is
**regenerated fresh per run** for single-method invocations — the
in-memory `_trial_data_cache` / `_session_cache` are guarded by
`if self.method == "all"` only, and there is no disk/persistent cache.
**Passing the same `--run-id` does NOT reproduce the users/tasks:**
`run_id` only pins the `user_id` suffix (`{name}_{run_id}_s{idx}`); the
generated content (name, tools, task, query) still varies run-to-run
because generation is a temp-1.0 no-seed LLM call. Within a session the
**profile is generated once** (`generate_session`, "design §2.1 Decision
3", drift off) and reused across all interactions, so the ProfileAgent
sees identical profile input each interaction — the primary reason profile
content is identical (ties to issue 1). Task-context is designed to evolve
(`evolve_task_context`) yet the stored task_context/conversation texts
were also identical per user in these runs — a secondary observation whose
internal cause (serialization/extraction collapsing the evolution) is
Cerebrum-side and out of scope here. Recorded only, no fix.

## Verification

- Smoke suite (`tests/modules/memory/ tests/modules/llm/test_ollama_context_window.py tests/environment/`):
  **500 passed, 24 skipped**.
- Both golden equivalence tests (`test_gate_policy_golden_equivalence.py`,
  `test_injector_golden_equivalence.py`) unchanged and passing.
- The usage-labeler regression asserts the held-out test balanced accuracy
  0.826 (±0.05) at the config thresholds and proves an always-"used"
  labeler fails the floor.

# Gate Learner Investigation Report

Read-only investigation establishing the facts the gate-learner
subtasks depend on. No source files were modified. All file:line
references are from the working tree at investigation time; line numbers
in `manager.py` are approximate (the file is ~2300 lines) and cite the
nearest stable anchor.

Environment: macOS, `.venv` Python 3.11, kernel repo
`github.com/RyamL1221/AIOS`. The Cerebrum SDK is installed from git into
`.venv/lib/python3.11/site-packages/cerebrum/`.

---

## 0. Executive summary (drift up front)

The single most important finding is that **the "Mem0 algorithm" the
plan asks us to characterize is not running at all.** The provider calls
`client.add(content, infer=False)`, which bypasses Mem0's LLM fact
extraction and its two-pass ADD/UPDATE/DELETE dedup entirely. Each
`add_memory` persists exactly one raw-embedding record. Retrieval does
not call Mem0 `search()` either — it calls `get_all()` and computes
similarity from a **direct ChromaDB distance probe**. Consequently:

- The "two-pass vs ADD-only (v3)" question is **moot** — no extraction
  or merge pass runs, so a live contradiction test cannot distinguish
  algorithms that never execute. What matters is the raw-embedding
  store + the kernel's own gates.
- `mem0_default` (the prior paper's baseline) is a store-only path; its
  behavior is dominated by ChromaDB, not by Mem0's intelligence layer.
- Mem0 hybrid scoring (spaCy/BM25) is irrelevant: those extras are not
  installed, and the fused-score path is not on the read path anyway.

The three gates, the LinUCB bandit surface, and both rewiring paths are
all **already implemented and merged** (adaptive policy is currently
`enabled: true` in config). So the plan's Subtask 2 is **verification,
not implementation**. The bandit reward loop, including the recent P2-C
and P1-A V3 credit fixes, is merged.

---

## 1. Mem0 version and behavior

### 1.1 Installed version and history

- **Installed:** `mem0ai==2.0.0` (`pip show mem0ai`; `mem0.__version__`
  == `2.0.0`).
- **Pinned in:** `requirements.txt:83` → `mem0ai==2.0.0`.
- **History** (`git log -p -- requirements.txt`): `mem0ai` (unpinned) →
  `mem0ai>=1.0.11` → `mem0ai>=2.0.0` → `mem0ai==2.0.0` (hard pin in
  commit `61fbfa6`, "pin full dependency set"). There is **no** prior
  `0.1.x` pin in history. The prior paper's `mem0_default` therefore ran
  on a `2.0.0`-family Mem0 (`>=2.0.0` at the time), not an older 0.1.x
  line.

### 1.2 add() / search() call signatures (from the installed package)

```
Memory.add(self, messages, *, user_id=None, agent_id=None, run_id=None,
           metadata=None, infer=True, memory_type=None, prompt=None)
Memory.search(self, query, *, top_k=20, filters=None, threshold=0.1,
              rerank=False, **kwargs)
```

### 1.3 What the provider actually calls (`aios/memory/providers/mem0.py`)

- **add** (`add_memory`, ~L855): `client.add(memory_note.content,
  user_id=..., metadata=..., infer=False)`. The `infer=False` is
  deliberate and documented in-code: with `infer=True` Mem0 runs an LLM
  fact-extraction + hash-dedup pass that dropped semantically similar
  cross-trial content, storing 0 new records while reporting success.
  `infer=False` stores the raw content as one embedding, guaranteeing
  one record per add.
- **retrieve** (`retrieve_memory`, ~L1120): does **not** call
  `search()`. It calls `client.get_all(filters={"user_id": ...})`,
  normalizes the list, applies the cross-agent sharing filter only when
  `sharing_policy` is set, truncates to `k`, and attaches a
  `similarity` per result from `_raw_similarity_by_id`.
- **similarity source** (`_raw_similarity_by_id`, ~L1030): queries the
  per-user ChromaDB collection directly (`collection.query`) for the raw
  distance of every stored memory to the query embedding, then converts
  via `distance_to_similarity(distance, space)` (metric-aware; Chroma
  default metric is `l2` → `1/(1+distance)`). Mem0's own `score` is
  **`None`** on the `get_all` path (Mem0 drops it), so `score` in the
  result dicts is `None`; only `similarity` carries real signal.

### 1.4 Algorithm determination (empirical resolution)

A live contradiction test (`add()` a fact that contradicts an existing
memory, then check for UPDATE/DELETE events) was **not run**, because
the code path makes it uninformative: `infer=False` means Mem0 performs
**no extraction and no dedup/merge**, so neither the old two-pass
algorithm nor v3 ADD-only logic executes. The observable behavior is
"append one raw-embedding record per add," which is a property of the
`infer=False` store path, not of any Mem0 reconciliation algorithm.

**Implication for later subtasks:** consolidation/update/delete
(Subtask 14) cannot rely on Mem0's reconciliation. The provider does
expose `update_memory` (`client.update`, ~L960) and `remove_memory`
(`client.delete`, ~L920), which operate directly on ChromaDB records —
those work and are the levers for consolidation.

### 1.5 Score semantics and hybrid-scoring status

- **Score seen by gates = metric-aware similarity from raw ChromaDB
  distance**, not Mem0's fused score and not a bare cosine. For the
  default `l2` space the conversion is `1/(1+distance)` (bounded `(0,1]`,
  monotonic). A side-by-side "returned score vs raw cosine" comparison
  is therefore trivially answered by reading the code: the returned
  `similarity` **is** the converted raw distance; Mem0's `score` is
  `None` on this path.
- **Hybrid scoring (spaCy/BM25): inactive.** `pip list` shows only
  `nltk==3.9.4`; **no `spacy`, no `rank_bm25`.** Mem0's `[nlp]` extras
  are not installed. Moot regardless, since `search()` (the only path
  that would fuse scores) is not used.

---

## 2. Per-gate behavior trace

All three gate implementations live in `aios/memory/manager.py`. The
config currently has `adaptive_policy.enabled: true`, so the **adaptive**
branch is live and the static branch is dormant.

### 2.1 Write (novelty) gate — add path

- **Where:** `MemoryManager.address_request`, `add_memory` branch
  (~L1740). Adaptive decision in `_novelty_gate_admits` (~L520); static
  sibling `_static_novelty_gate_admits` (~L451); shared comparison
  `_novelty_admits(max_sim, threshold)` (~L440); shared task-type
  derivation `_note_task_type` (~L430).
- **Similarity computed:** `_candidate_novelty_probe(content, user_id,
  memory_type)` (~L470) issues one `retrieve_memory(k=5, user_id=...)`
  and takes `max_sim` = max `similarity` over up to 5 existing memories.
  So it is the **metric-aware ChromaDB similarity** (§1.5), against **at
  most 5** existing memories (the k=5 probe), not the whole store.
- **Comparison:** admit iff `max_sim < threshold`. Threshold comes from
  the `novelty_threshold` bandit (adaptive) or `resolve_threshold`
  (static).
- **Fate of rejected items:** not written. Returns
  `MemoryResponse(success=True, memory_id=None)`, releases the write
  barrier, and (adaptive only) applies an **inline** reject reward
  (`_reward_novelty_reject`, ~L700) — confidence-scaled percentile-rank
  with subsampling `p=0.15`.
- **Ordering vs Mem0:** the gate runs **before** `provider.add_memory`.
  Because `infer=False`, Mem0 cannot subsequently merge or drop an
  admitted fact — what the gate admits is stored verbatim as one record.
- **Bootstrap fail-open (adaptive only):** if the threshold would reject
  but no memory of this `memory_type` exists yet for the user
  (`has_type=False`), admit anyway so the type can bootstrap.
- **Extraction output / type field for Subtask 8:** there is **no Mem0
  extraction output** to seed fact typing (`infer=False`). The only
  type signal is the kernel's own `metadata["memory_type"]`
  (`profile` / `task_context` / `conversation`), set by the SDK
  agents / ConversationExtractor. `_note_task_type` reads it.

### 2.2 Retrieval (similarity) gate

- **Where:** `_apply_retrieval_policy` (~L1140), Gate 1. Shared filter
  `_filter_by_similarity` (~L1600). Static sibling
  `_apply_static_retrieval_policy` (~L1680).
- **top_k / limit:** the provider truncates to `k` inside
  `retrieve_memory`. The **kernel/syscall** retrieve uses whatever `k`
  the caller sets. The **ContextInjector** own-memory query sets
  `k = max_injected_memories` (config = 10); the shared query over-fetches
  `k = max_memories * 4` (`context_injector.py`, `_retrieve_shared_memories`).
- **Sequence Mem0 → gate output:** provider returns results (already
  sharing-filtered + truncated to `k`, each carrying `similarity`); the
  gate drops any result with `similarity < threshold` (fail-open when
  `similarity is None`); order preserved.
- **Score seen:** the metric-aware **raw-distance similarity** (§1.5),
  not Mem0's fused score.
- **Fate of rejected items:** filtered out of the returned list. Total
  wipeout of a non-empty set triggers the **per-arm bootstrap fail-open**
  (adaptive only) — keep the full set while the selected arm's
  `arm_update_count < BOOTSTRAP_MIN_UPDATES(=1)`; otherwise honor the
  converged arm and return `[]`.

### 2.3 Injection (redundancy) gate

- **Where deduplication runs:** in **both** the kernel syscall path and
  the ContextInjector, via the **same** `_dedupe_by_redundancy`
  (~L1640, Gate 2 of `_apply_retrieval_policy`). The reward-eligible
  invocation is in `ContextInjector.inject` on the **merged own+shared**
  set (`context_injector.py`), before the fixed relevance/user/sharing/
  token filters. The syscall path also runs the filter but with
  `record_decisions=False`.
- **Pairwise similarity:** re-embeds with a lazily-loaded
  `all-MiniLM-L6-v2` SentenceTransformer (`_pairwise_cosine` /
  `_get_redundancy_model`, ~L1470). This is a **separate embedding space**
  from the retriever/novelty similarity — cost is one model load
  (first use) plus an encode per compared pair, per request.
- **Which duplicate is kept:** the **earlier (higher-ranked)** result;
  results are walked in relevance order and a later near-duplicate
  (pairwise cosine `> threshold`) is dropped.
- **Timestamps for "keep-newer":** available. Each result dict carries
  `timestamp` (provider populates it; the injector's `_format_memory_block`
  prints `- [timestamp] content`). So a "keep the newer one" rule is
  feasible with data already present, though the current rule is
  keep-higher-ranked, not keep-newer.
- **Token budget:** yes. `max_memory_tokens` (config = 2000) enforced by
  `_truncate_by_token_budget` (`context_injector.py`), dropping
  lowest-scored memories from the tail. Also `relevance_threshold`
  (config = 0.3) and `max_injected_memories` (config = 10).
- **Prompt assembly (hot-set insertion point for Subtask 13):**
  `ContextInjector._format_memory_block` (`context_injector.py`, ~L900)
  builds the `===== MEMORY CONTEXT =====` block; `inject()` prepends it
  as a `role: system` message at index 0 of `query.messages`. That block
  builder is where a hot-set section would be inserted.

### 2.4 Paths that bypass a gate (called out explicitly)

- **Syscall retrieve path records nothing.** `address_request`'s
  `retrieve_memory` branch calls `_apply_retrieval_policy(...,
  record_decisions=False)` unconditionally (~L1850). It still FILTERS
  but is not reward-eligible (benchmark-instrumentation-only: audit
  probe + SDK `search_memories`). The **injector is the sole
  reward-eligible retrieve gate** (`decision_key_kind="injector"`, key
  `__injector__{trial_id}`).
- **`retrieve_memory_raw` bypasses the retrieve gates entirely** (~L1920)
  — returns raw `MemoryNote`s with no similarity and no gate. Used by SDK
  agents' `search_memories_raw` existence checks.
- **ConversationExtractor writes now go THROUGH the novelty gate** (see
  §4) — previously a bypass, now fixed.

---

## 3. Bandit surface inventory

Module: `aios/memory/policy.py` (`PolicyManager`, `LinUCBBandit`,
`build_context_vector`, `JUDGE_MAX_SCORE`). Reward logger:
`aios/memory/policy_log.py` (`PolicyTrialLogger`). Reverse-syscall
schema: `aios/memory/schemas.py` (`ReportRewardQuery` /
`ReportRewardResponse`).

### 3.1 Components and call sites

| Component | Location | Call sites into it | Reuse class |
|---|---|---|---|
| `LinUCBBandit` | `policy.py` | Only via `PolicyManager` | **LinUCB-specific** |
| `build_context_vector` / `_one_hot` / `CONTEXT_DIM` | `policy.py` | `PolicyManager.select_threshold`, `arm_scores` | **LinUCB-specific** (one-hot `(llm_core, task_type)`) |
| `PolicyManager.select_threshold` | `policy.py` | `manager.py`: `_novelty_gate_admits` (~L525), `_apply_retrieval_policy` sim (~L1250) + redundancy (~L1300) | **Reusable behind an interface** (name→threshold+arm+ctx) |
| `PolicyManager.update` | `policy.py` | `manager.py`: `report_reward` (~L2270), `_reward_novelty_reject` (~L760) | **Reusable behind an interface** (name, arm, ctx, reward) |
| `PolicyManager.arm_update_count` | `policy.py` | `manager.py` bootstrap fail-open (~L1240, ~L1310) | **Reusable behind an interface** |
| `JUDGE_MAX_SCORE=5.0` normalization | `policy.py` `update` | sole reward choke point | **Reusable as-is** (judge-scale constant) |
| `PolicyTrialLogger` | `policy_log.py` | `manager.py` select/reward events | **Reusable as-is** (generic JSONL) |
| `ReportRewardQuery/Response` | `schemas.py` | `syscall.py`, `manager.py` | **Reusable as-is** (transport) |
| `_pending_reward_decisions` + `_record_decision` | `manager.py` | add/retrieve/injector gates + `report_reward` | **Reusable behind an interface** (decision ledger; tuples are bandit-shaped but the pattern is generic) |

**ACTION_SPACES** (`policy.py`, extended DOWNWARD, current authoritative
values — supersede any 0.50-floor doc):
- `novelty_threshold`: `[0.1,0.2,0.3,0.4,0.50,0.59,0.68,0.77,0.86,0.95]` (10 arms)
- `similarity_threshold`: `[0.0,0.1,0.2,0.3,0.4,0.50,0.60,0.70,0.80,0.90,0.95]` (11 arms)
- `redundancy_threshold`: `[0.1,0.2,0.3,0.4,0.50,0.60,0.70,0.80,0.90,0.95]` (10 arms)

### 3.2 report_reward flow and payload

Flow: `syscall.py execute_request` → matches `ReportRewardQuery` →
`execute_memory_syscall` → `MemorySyscall` on the memory queue →
`MemoryManager.address_request` `report_reward` branch (~L1690) →
`MemoryManager.report_reward` (~L1990) → `PolicyManager.update` per
decision. HTTP entry is the dedicated `POST /memory/report_reward`
(no SDK change needed). Payload (`schemas.py`):
`memory_ids_involved: list[str]`, `reward_value: float`,
`trial_metadata: dict` (carries `trial_id`).

**Reward-normalization fix status: MERGED.** `PolicyManager.update`
normalizes `reward / JUDGE_MAX_SCORE (=5.0)` at the single choke point
(`policy.py`). Attribution is **equal-split v2** (`reward/N` across N
decisions in the call), also merged. Two further credit fixes are merged
in `report_reward`:
- **P2-C** (decisive-only novelty): a non-decisive novelty decision
  (`dec_decisive is False`) is updated with reward `0.0`.
- **P1-A V3** (kept-wipeout counterfactual): a similarity decision
  marked `counterfactual=True` (fail-open kept a total wipeout) is
  updated with reward `0.0` but still updated (breaks the cold-start
  deadlock).

### 3.3 Precedence between static and adaptive

In `address_request` (both add and retrieve branches): the adaptive
`if getattr(self,"_adaptive_enabled",False):` is checked **first**; the
static path is a sibling `elif _static_thresholds_enabled`. If both flags
were true, adaptive wins and static never fires. Both-off = frozen
baseline (no gate branch runs). Mutual exclusivity is a **documented
convention, unenforced** (fast-follow noted in `KERNEL_SHARED_TUNED_REPORT.md`).

### 3.4 Config keys and logger

- `memory.adaptive_policy.enabled` (**currently `true`**), `alpha: 1.0`,
  `reject_reward: 2.0`, `reject_reward_sample_rate: 0.15`,
  `trial_log: logs/policy_trials.jsonl` (config.yaml ~L114-131).
- `memory.static_thresholds.enabled` (`false`) with **real tuned
  overrides baked in** per gate for `gpt-4o` / `llama3.1:8b` /
  `qwen2.5:7b` (config.yaml ~L160-170).
- `memory.gate_trace.enabled: true` (config.yaml ~L91; marked "S24
  live-verify ONLY; revert after the run").
- `policy_trials.jsonl` writer: `policy_log.py` `_write`; schema =
  `select` events (`trial_id, bandit, gate, value, arm_index, llm_core,
  task_type, context, ts, run_id`, plus optional `fail_open/forced/
  decisive/wipeout_kept`) and `reward` events (`trial_id, bandit,
  arm_index, reward, memory_id, task_type, gate, ts, run_id`, plus
  optional `forced/decisive/counterfactual`).

### 3.5 Tests covering these paths (`tests/modules/memory/`)

`test_policy_manager.py`, `test_adaptive_novelty_gate.py`,
`test_adaptive_retrieval_gate.py`, `test_report_reward_dispatch.py`,
`test_policy_trial_logging.py`, `test_p1a_p2c_credit_fixes.py`,
`test_empty_retrieval_credit.py`, `test_empty_retrieval_convergence.py`,
`test_bootstrap_failopen.py`, `test_novelty_bootstrap_failopen.py`,
`test_static_thresholds.py`, `test_static_threshold_gate.py`,
`test_gate_trace_logging.py`, `test_similarity_score_exposed.py`,
`test_upsert_evolution_under_gates.py`.

---

## 4. Rewiring status

**Both paths: DONE.**

- **ContextInjector** (`aios/memory/context_injector.py`): confirmed.
  Retrieval goes through `provider.retrieve_memory` (own) +
  `_retrieve_shared_memories` (shared), then the **injector runs the
  retrieve gate** on the merged set (`inject()`, the
  `_apply_retrieval_policy(..., record_decisions=True,
  decision_key_kind="injector")` block) — reward-eligible, sole retrieve
  gate. Empty-retrieval still records a decision.
- **ConversationExtractor** (`aios/memory/conversation_extractor.py`):
  confirmed. `_store_conversation` builds an `add_memory` MemoryQuery +
  a `MemorySyscall` data-carrier and calls
  `MemoryManager.address_request` (Route B) — so conversational writes go
  **through the novelty gate** (previously called `provider.add_memory`
  directly, bypassing it). Rejection = log-and-drop
  (`memory_id=None` → "gated out" INFO). `memory_type="conversation"`.
- **Wiring** (`runtime/launch.py` ~L410-442): `syscall_executor
  .context_injector`, `.conversation_extractor`, and `.memory_manager`
  are all set when `provider == "mem0"`.

Therefore **Subtask 2 is verification-only.**

---

## 5. Response–injection correlation and token sources

### 5.1 Identifiers available at both injection and response

In `syscall.py execute_request` (chat branch, ~L725-810), the same scope
holds: `agent_name`, the resolved `injection_diag` (including
`resolved_user_id` and — when `gate_trace` is on — a per-entry
`injected_memories` list with `memory_id`/`similarity`/`owner_agent`),
the per-request `request_user_id` (`LLMQuery._request_user_id`) and
`request_trial_id` (`LLMQuery._request_trial_id`), and the `llm_response`.
Token usage is stamped on the syscall (`set_token_usage`) and surfaced as
a sibling `token_usage` key by `_execute_syscall`.

Threading chain for `trial_id`: `QueryRequest.trial_id`
(`launch.py:173`) → `query._request_trial_id` (`launch.py:853`) →
`inject(trial_id=...)` → `mem_query.params["trial_id"]` →
`_extract_trial_id` → reward key `__injector__{trial_id}`.

### 5.2 Can the kernel associate a response with its injected memory ids?

**Yes.** The injected memory ids (via `injection_diag["injected_memories"]`
when `gate_trace` is enabled) and the LLM response are produced in the
same `execute_request` scope, and both are keyed by the same `trial_id`.
The response envelope already forwards a mapped `injection_diagnostics`
block (owner_agent/memory_type/match_score/memory_id) when the per-entry
list exists (`syscall.py` ~L790).

**Minimal fix (input to Subtask 6):** correlation is already possible for
benchmark runs via `trial_id` + `injection_diagnostics`. The one caveat:
the per-entry `injected_memories` list is only populated when
`gate_trace.enabled` is true. If Subtask 6 needs the correlation
unconditionally (outside a gate-trace run), the minimal change is to
populate `injected_memories` regardless of the trace flag (or thread the
injected id list onto the response envelope independent of `gate_trace`).

### 5.3 Token-source attribution (input to Subtask 5)

- Token usage is captured in `aios/llm_core/adapter.py` `_get_model_response`
  **only on the LiteLLM (`isinstance(model, str)`) branch** (`usage =
  getattr(response, "usage", None)`, ~L922; returned in the 3-tuple and
  set via `set_token_usage`, ~L776). The OpenAI-client, HfLocalBackend,
  and context-manager branches return `usage=None` by design.
- **Answer-generation vs Mem0-extraction split is trivial here:** because
  the provider uses `infer=False`, Mem0 performs **no LLM call** for
  extraction — there are **no extraction tokens to attribute**. All
  captured tokens are answer-generation. (If `infer` were ever turned on,
  Mem0's extraction LLM calls would bypass the adapter entirely and would
  not be captured — but that is not the current path.)

---

## 6. Judge location

The GPT-5.4 judge prompt and output parser live in the **Cerebrum
benchmark harness (`benchmarks/shared_memory/`)**, which is **not present
on this machine**: the installed `cerebrum` package
(`.venv/.../cerebrum/`) has no `benchmarks` dir, and no local Cerebrum
working checkout was found in the usual locations. So the judge's exact
prompt text and parser could not be read directly.

What is known from kernel-side evidence (`policy.py` `JUDGE_MAX_SCORE`
docstring): the judge scores each trial on **three dimensions — Profile
Usage, Task Usage, Integration — each on a 1–5 scale**, and the reward
reported back is on that same 1–5 scale (max 5.0). Subtask 7's
"add a missing-facts field" extends this schema **in the Cerebrum repo**,
not here.

---

## 7. Tuned coordinate-search status

- The **static-threshold lookup mechanism is fully built** in the kernel
  (`static_thresholds.py` + the wired gates), verified by
  `test_static_thresholds.py` / `test_static_threshold_gate.py` and the
  `scripts/policy_pilot.py --mode kernel-shared-tuned` pilot (see
  `docs/KERNEL_SHARED_TUNED_REPORT.md`).
- The **search runner itself is a separate offline process, not in this
  repo** (per `KERNEL_SHARED_TUNED_REPORT.md` §7 and §6 "No search /
  optimization implemented"). It would live in the Cerebrum harness,
  which is absent here.
- **Its output IS present**, baked into `config.yaml`
  `memory.static_thresholds` overrides (real, not placeholder):
  - novelty: default 0.7; gpt-4o 0.7, llama3.1:8b 0.6, qwen2.5:7b 0.6
  - similarity: default 0.7; gpt-4o 0.8, llama3.1:8b 0.5, qwen2.5:7b 0.9
  - redundancy: default 0.7; gpt-4o 0.5, llama3.1:8b 0.5, qwen2.5:7b 0.7
- **Parameter grid:** the search is over the three per-`(llm_core)`
  thresholds above. The exact value grid the offline runner swept is
  **not recorded in this repo** (the runner is external); only the
  winning points are recorded. This is a gap flagged for Subtask 15 /
  decision (d).

---

## 8. Drift from the plan's assumptions

1. **"Which Mem0 algorithm is running" is the wrong question.** The
   provider runs `infer=False`, so no Mem0 extraction/dedup algorithm
   runs at all (§0, §1.3–1.4). The plan's live-contradiction test is
   uninformative under `infer=False`.
2. **Retrieval does not use Mem0 `search()`** — it uses `get_all()` + a
   direct ChromaDB distance probe (§1.3). "Mem0's fused score" is never
   on the read path; gates see a metric-aware raw-distance similarity.
3. **Hybrid scoring is not installed and not used** (§1.5).
4. **Gates are already implemented and adaptive is ON** — Subtask 2 is
   verification, not implementation (§2, §4).
5. **Reward-normalization + equal-split + P2-C + P1-A V3 are all merged**
   (§3.2). The plan implies the reward loop may be unfinished; it is
   closed (closure verified; learning-quality is still open per the
   steering doc).
6. **Judge and tuned-search runner are Cerebrum-side** (§6, §7). At the
   time of the main report the Cerebrum checkout had not been located;
   the **addendum (§10.3) found it** at
   `~/Library/Mobile Documents/.../VSCode/Cerebrum` and read both — so
   this item is now RESOLVED (see §10.3), superseding the original
   "absent locally" note.
7. **Novelty similarity is against at most 5 existing memories** (the k=5
   probe), not the whole store (§2.1).
8. **(addendum §10.1) The static injector `relevance_threshold` is
   currently inert** — it compares `score` (always `None` on the Mem0
   `get_all` path), so it never filters. Even against `similarity` it
   could not compare it at all — it reads `score`, never `similarity`.
   (Subtask 2 numerically corrected the similarity floor to 0.2, not
   0.333 — Chroma returns squared L2; the inertness reason is the `None`
   score, not the floor. See §10.1 correction.)
9. **(addendum §10.3) `mem0_default` is NOT a raw-Mem0-native baseline.**
   It runs the same kernel 3-agent pipeline as `kernel_shared` with
   `share_memory=False` (private memories) — same `infer=False` store
   path — so it isolates *sharing*, not "Mem0's native intelligence."
10. **(addendum §10.3) The tuned coordinate search DID run and its
    results are recorded** (`results/threshold_search_full/`, 45 dirs =
    3 models × 3 gates × 5 grid values), on exactly the planned grid
    `{0.5,0.6,0.7,0.8,0.9}`. The plan's decision (d) framed this as
    possibly-absent; it exists.

---

## 9. Open decisions

**(a) Bandit disposition.** LinUCB is fully merged, currently `enabled`,
and its call sites (`select_threshold`/`update`/`arm_update_count`) are
already an interface-shaped surface (§3.1). Recommendation to decide:
**keep LinUCB as its own condition** (`kernel_shared_bandit`) alongside
the new learner as `kernel_shared_adaptive`, rather than retire it — the
reuse-behind-interface classification makes running both cheap, and the
prior 900-trial run is invalidated (steering doc), so a clean bandit
baseline is worth preserving for comparison.

**(b) Mem0 version.** Installed `2.0.0`; the prior paper's `mem0_default`
also ran on the `2.0.0` family (no 0.1.x in history). Because the path is
`infer=False` (store-only), the Mem0 version has little behavioral
leverage. Recommendation: **pin to `2.0.0` (status quo)** and do NOT
re-run `mem0_default` for version reasons; only re-run if `infer` policy
changes.

**(c) Rewiring — implementation or verification.** **Verification only.**
Both ContextInjector and ConversationExtractor are rewired and wired in
`launch.py` (§4). Subtask 2 should confirm behavior with tests, not
implement.

**(d) Relative cutoff (δ) initialization.** Two options:
(i) derive δ's start from the tuned absolute thresholds on pilot data —
feasible since tuned winners exist in config (§7) and the retriever
similarity distribution is observable via `gate_trace` / `--mode calib`;
(ii) add δ to the tuned coordinate search — blocked by the search runner
being external/absent (§7). Recommendation: **(i)** to unblock locally,
since the tuned absolute thresholds and a similarity-distribution probe
are both available here; fall back to (ii) only if the Cerebrum runner
becomes available.

**(e) Static all-mechanisms variant.** Whether to add a condition with
all new mechanisms enabled but parameters fixed (to separate mechanism
benefit from learning benefit). This needs its **own offline search** for
the fixed parameter values, which — like (d)(ii) — depends on the
external search runner. Recommendation: **defer** the all-mechanisms
static variant until the offline search is runnable; note it as a planned
condition so the config schema (`static_thresholds`) already supports it.

---

## Appendix: primary file:line anchors

- `aios/memory/providers/mem0.py`: `add_memory` `infer=False` ~L855;
  `retrieve_memory` `get_all` ~L1120; `_raw_similarity_by_id` ~L1030;
  `update`/`delete` ~L960/~L920.
- `aios/memory/manager.py`: `_novelty_gate_admits` ~L520;
  `_candidate_novelty_probe` ~L470; `_reward_novelty_reject` ~L700;
  `_apply_retrieval_policy` ~L1140; `_filter_by_similarity` ~L1600;
  `_dedupe_by_redundancy` ~L1640; `_pairwise_cosine` ~L1470;
  `address_request` add ~L1740 / retrieve ~L1830 / report_reward ~L1690;
  `report_reward` ~L1990; `sync_llm_from_query` ~L1955.
- `aios/memory/policy.py`: `ACTION_SPACES`, `LinUCBBandit`,
  `PolicyManager`, `JUDGE_MAX_SCORE`.
- `aios/memory/policy_log.py`: `PolicyTrialLogger` (schema).
- `aios/memory/context_injector.py`: `inject` (injector gate),
  `_format_memory_block`, `_truncate_by_token_budget`,
  `_retrieve_shared_memories`, `_merge_and_deduplicate`.
- `aios/memory/conversation_extractor.py`: `_store_conversation`
  (Route B).
- `aios/syscall/syscall.py`: `execute_request` chat branch ~L725;
  `_execute_syscall` barrier stamping + `token_usage` sibling.
- `aios/llm_core/adapter.py`: `_get_model_response` usage capture ~L922;
  `set_token_usage` ~L776.
- `runtime/launch.py`: personalization wiring ~L410-442; `trial_id`
  request field L173 / attach L853.
- `aios/config/config.yaml`: `gate_trace` ~L91; `adaptive_policy`
  ~L114-131; `static_thresholds` ~L160-170.

---

## §10 Addendum

Still read-only. This addendum resolves three items the main report left
partial: the live Chroma distance metric and embedding normalization
(and what they imply for `relevance_threshold`), the exact behavior of
the three fixed injector filters with log evidence, and the Cerebrum
harness (judge, `mem0_default` call path, tuned search runner + grid),
which was located after the main report was written. It updates §8 and
§9 accordingly.

### 10.1 Chroma distance metric, embedding normalization, similarity range

Live probe of the on-disk store `.mem0/chroma` (`chromadb.PersistentClient`),
76 collections; the largest per-user collections hold 17 records.

- **Distance metric = `l2`.** Every collection reports
  `hnsw:space == "l2"` (read via `collection._model.configuration_json
  ["hnsw"]["space"]`). This matches the provider's defensive default in
  `Mem0Provider._collection_space` and `distance_to_similarity`'s `l2`
  branch (`sim = 1/(1+distance)`).
- **Embeddings are L2-normalized.** `nomic-embed-text`, dim **768**;
  every sampled embedding has L2 norm **exactly 1.0000**. So the vectors
  live on the unit sphere.
- **Observed similarity range on real stored memories** (query each of
  the 17 stored embeddings against the collection, drop the self-match):
  cross-memory `similarity` **min 0.5482, max 0.9784, mean 0.8906**;
  self-match = 1.0. Raw `l2` distances between distinct memories cluster
  around **0.71–0.82** (self = 0.0).
- **CORRECTION (Subtask 2, numerically verified): Chroma returns
  SQUARED L2, so the floor is 0.2, not 0.333.** An earlier draft of this
  section assumed Chroma's reported distance was *plain* Euclidean. A
  direct numeric check (see `docs/GATE_ROUTING_VERIFICATION.md` →
  "Distance-scale check") disproves that: for a stored pair with
  cosine 0.5879, Chroma reported `0.824118`, which equals the **squared**
  Euclidean distance `2(1−cos) = 0.824117` (plain Euclidean is
  `0.907809` — not what Chroma returns). So the exact mapping is:
  - Chroma distance `d = 2(1 − cos)` for unit-norm vectors.
  - Gate similarity `sim = 1/(1 + d) = 1/(1 + 2(1 − cos))`.
  - `cos ∈ [−1, 1] ⇒ d ∈ [0, 4] ⇒ sim ∈ [0.2, 1.0]` — the **minimum
    achievable gate similarity is 0.2**, not 0.333.
  - Sample mapping: `cos 0.55 → sim 0.526`, `cos 0.89 → sim 0.820`,
    `cos 0.98 → sim 0.962`.
- **Consequence — the similarity scale is a high, narrow band.** The
  code's `sim = 1/(1+d) ∈ [0.2, 1.0]`. The **minimum achievable
  similarity is 0.2**, and in practice distinct memories sit ≈0.55–0.98
  as gate similarity (the underlying cosine range is ≈0.49–0.99, mean
  ≈0.92 across 6 collections — see the multi-collection table in
  `GATE_ROUTING_VERIFICATION.md`). This is
  why the adaptive/static thresholds calibrate high and why the action
  spaces were extended (see steering doc); it also means the redundancy
  gate's separately-embedded MiniLM cosine is on a *different, lower*
  scale (calibration caveat in the steering doc).
- **Can `relevance_threshold: 0.3` ever filter? No — twice over.**
  (1) The injector relevance filter compares `mem.get("score")`
  (`context_injector.py:398-401`), and `score` is **`None`** on the Mem0
  `get_all` path (§1.3), so the `score is None → keep` branch always
  fires and nothing is dropped. (2) Even if it compared `similarity`
  instead, the floor is 0.2 (corrected above), which is *below* 0.3 —
  so a 0.3 threshold COULD in principle drop the lowest-similarity
  results. But (1) still holds: the relevance filter compares `score`
  (None), never `similarity`, so `relevance_threshold: 0.3` is **inert**
  in the current configuration regardless. (The earlier claim that the
  floor 0.333 > 0.3 made it inert "twice over" was based on the wrong
  distance scale; the operative reason it is inert is the `None` score.)

### 10.2 Fixed injector filters — file:line, order, compared score, evidence

All in `aios/memory/context_injector.py`. Config values from
`config.yaml` (`max_injected_memories: 10`, `relevance_threshold: 0.3`,
`max_memory_tokens: 2000`).

| Filter | Config read | Applied at | Compares | Order vs reward-eligible gate |
|---|---|---|---|---|
| `max_injected_memories` | L45-48 | as `k` at retrieval (L169), no late slice | n/a (retrieval `k`) | **before** the gate (bounds candidate set) |
| `relevance_threshold` | L48-51 | L397-411 | `mem.get("score")` (None→keep, else `score >= 0.3`) | **after** the gate (gate at L374-388) |
| `max_memory_tokens` | L51 | `_truncate_by_token_budget` L957-972 | token estimate of the formatted block (`words*1.3`) vs 2000 | **after** the gate, **last** filter |

- **Ordering (single pass in `inject()`):** merged own+shared set →
  **reward-eligible gate** (`_apply_retrieval_policy`, L374-388) →
  relevance (L397) → user-partition (L~455) → sharing-policy (L~490) →
  sort-by-score → format → **token budget (L566, last)**. The
  `_gt_stages` counters record `candidates` (pre-gate) then
  `after_relevance`/`after_user_filter`/`after_sharing`/
  `after_max_memories`/`after_token_budget`.
- **`max_injected_memories` is not a late cut.** There is no explicit
  slice to `max_memories` after filtering; it acts only as the retrieval
  `k`. `_gt_stages["after_max_memories"]` (L563) is set after formatting
  and equals `after_sharing` in practice.
- **GATE_TRACE log evidence (`kernel.log`, 184 `INJECTOR_TRACE` lines):**
  - `candidates → after_relevance` **does** shrink (e.g. `3→1`, `4→0`,
    `11→4`). But because `score` is `None`, the relevance filter keeps
    everything — so **that shrink is the gate's work**, not relevance.
    The gate runs just before and mutates `results`, and `after_relevance`
    is measured after both. **Caveat for anyone reading these traces:**
    `after_relevance` conflates the (active) gate with the (inert)
    relevance filter.
  - In **every** observed row `after_relevance == after_user_filter ==
    after_sharing == after_max_memories` — so the user-partition and
    sharing filters removed **no** post-gate rows in this sample.
  - `after_token_budget` cut rows in exactly **one** observed trial
    (`candidates=11 … after_relevance=4 … after_token_budget=3`).
  - **Net:** of the three fixed injector filters, `relevance_threshold`
    removed nothing (structurally inert, §10.1), user/sharing removed
    nothing post-gate in the sample, and `max_memory_tokens` removed a
    single row once. The reward-eligible gate is doing essentially all
    of the post-retrieval pruning.

### 10.3 Cerebrum harness (judge, mem0_default, tuned search)

Cerebrum checkout located at
`~/Library/Mobile Documents/com~apple~CloudDocs/Documents/VSCode/Cerebrum`;
benchmark under `benchmarks/shared_memory/`.

**Judge** (`benchmarks/shared_memory/judge.py`, class `LLMJudge`):
- **Prompt location:** `_build_judge_prompt_v1` (holistic) and
  `_build_judge_prompt_v2` (decomposed), dispatched by `rubric_version`.
  v1 asks for a single 1–5 per dimension (Profile Usage, Task Usage,
  Integration). v2 decomposes each dimension into **5 binary criteria**;
  the dimension score is the **sum** (0–5), recomputed from the criteria
  in `_parse_v2_scores` (the model's reported `score` is not trusted over
  the criteria sum).
- **Judge model:** resolved from config by default; the threshold search
  pins `DEFAULT_SEARCH_JUDGE_MODEL = "gpt-5.4:azure"` (the "GPT-5.4"
  judge).
- **Output schema** (`_build_response_format`): v1 flat 6-key
  (`profile_usage_score`, `task_usage_score`, `integration_score` +
  three `*_reasoning`); v2 nested per-dimension
  `{criteria{"1".."5"}, score, justification}`. Parsed into
  `JudgeScores` (`models.py`): the three dimension scores +
  `rubric_version` + `criteria_breakdown` + `token_usage`.
- **No missing-facts field yet** — the schema has criteria/justification
  but nothing enumerating memory facts the response omitted. **This is
  what Subtask 7 extends.**

**Reward derivation** (`run_evaluation.py:544-551`):
```
reward_scores = [s for s in (profile_usage_score, task_usage_score,
                             integration_score) if s is not None]
reward_value  = sum(reward_scores) / len(reward_scores)   # 0.0 if none
```
So the scalar reward sent to the kernel's `report_reward` is the **mean
of the three judge dimensions** (1–5 for v1, 0–5 for v2). `trial_metadata`
carries the three individual scores + `condition` + `method`;
`memory_ids_involved = retrieval_log.injected_memory_ids`. Note this
reward is a mean (≤5), while the kernel's `JUDGE_MAX_SCORE = 5.0`
normalization divides by 5 — consistent (the mean of 1–5 values is itself
on the 1–5 scale).

**`mem0_default` call path** (`pipeline.py:748-772`,
`_run_mem0_default`): runs the **same `AgentPipeline` as `kernel_shared`,
through the kernel**, but with **`share_memory=False`** (ProfileAgent/
TaskAgent write with `sharing_policy="private"`, so the kernel's
`auto_inject` never surfaces them cross-agent to AssistantAgent). The
benchmark code imports Mem0 **nowhere** (no `from mem0`, no `.add(`, no
`infer=` in `benchmarks/shared_memory/*.py`). **Evidence-backed
conclusion:** `mem0_default` therefore uses the kernel provider with the
same **`infer=False`** store path as every other condition — it is
**not** a raw-Mem0-with-native-intelligence baseline. The only variable
between `kernel_shared` and `mem0_default` is shared-vs-private memory.

**Tuned search runner** (`benchmarks/shared_memory/threshold_search.py`,
driven by `_full_search_driver.py`):
- **Grid:** `DEFAULT_CANDIDATE_GRID = (0.5, 0.6, 0.7, 0.8, 0.9)` —
  **exactly** the grid the plan assumed. Coordinate search, three steps
  per model (novelty → similarity → redundancy), first-best tie-break to
  the lower grid value.
- **Mechanics:** each candidate = a wildcard-on-`llm_core` override; the
  runner surgically edits `config.yaml`, requires
  `static_thresholds.enabled=true` **and** `adaptive_policy.enabled=false`,
  does a **full kernel process restart** per candidate (`POST /core/refresh`
  does not apply `static_thresholds` changes), and verifies via
  `GET /memory/gating_status`.
- **Results ARE recorded:** `results/threshold_search_full/` contains
  **45 directories** = 3 models (`gpt-4o`, `llama3.1_8b`, `qwen2.5_7b`)
  × 3 gates × 5 grid values, each with a
  `results_kernel_shared_tuned.json`; plus per-model tuned reports under
  `results/tuned_report_v2/{gpt4o,qwen25_7b,llama31_8b}/`. **All winners
  baked into `config.yaml` `static_thresholds` (0.5–0.9) fall on the
  grid.**

### 10.4 Updates to §8 and §9

- **§8 drift:** items 6, 8, 9, 10 added/updated (judge+tuned-search now
  resolved via §10.3; `relevance_threshold` inert; `mem0_default` is
  kernel-store-only private, not raw Mem0; tuned search ran and is
  recorded).
- **§9(b) Mem0 version:** unchanged recommendation (pin `2.0.0`),
  **reinforced**: `mem0_default` uses the same `infer=False` kernel path
  (§10.3), so the Mem0 version has essentially no behavioral leverage on
  any condition. No re-run needed for version reasons.
- **§9(d) Relative cutoff (δ) initialization:** the addendum makes
  option (i) clearly the right call. The tuned absolute thresholds exist
  (config winners on the `{0.5..0.9}` grid, §10.3) **and** the live
  similarity distribution is now measured (gate sim ≈0.55–0.98, floor
  0.2; underlying cosine ≈0.49–0.99, §10.1 as corrected in Subtask 2) —
  both inputs needed to derive δ's start are in hand locally,
  with no dependence on re-running the external search.
- **§9(e) Static all-mechanisms variant:** the offline search runner and
  its grid are present and runnable locally (§10.3), so the earlier
  "defer — depends on an absent external runner" caveat is **relaxed**:
  an all-mechanisms static search is now feasible in-repo; the decision
  becomes a scoping choice, not a blocked one.
- **§9(a)/(c):** unchanged.
- **New note for Subtask 7 (judge):** the judge schema (v1/v2) has no
  facts-omitted field today (§10.3); adding a "missing-facts" field is a
  Cerebrum-side change to `judge.py` (`_build_judge_prompt_v*`,
  `_build_response_format`, `_parse_v2_scores`) and `models.py`
  (`JudgeScores`), not a kernel change.

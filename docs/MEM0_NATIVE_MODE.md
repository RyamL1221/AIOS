# Native Mem0 Provider Mode

Subtask 3 adds a `memory.mem0.mode` switch to the Mem0 provider:

- **`kernel`** (default) — today's behavior, byte-for-byte: writes use
  `infer=False` (raw content stored), retrieval uses `get_all()` + a
  direct ChromaDB distance probe, and the kernel gates
  (novelty/similarity/redundancy, adaptive or static) apply.
- **`native`** — off-the-shelf Mem0: writes use `infer=True` (Mem0's own
  LLM fact extraction), retrieval uses Mem0 `search()` (Mem0's own
  score), all agents share one `user_id` scope, and **all kernel gates
  are bypassed** regardless of the gating flags. This is what the
  `mem0_native` baseline runs on.

The `kernel` path is unchanged: the golden-output equivalence test
(`test_injector_golden_equivalence.py`) and the existing memory suite
pass unchanged.

---

## 1. Installed Mem0 algorithm (`mem0ai==2.0.0`)

Read from the installed package source
(`.venv/lib/python3.11/site-packages/mem0/`).

- **`add(infer=True)` is the single-pass "V3 phased batch pipeline",
  ADD-only** — NOT the older two-pass ADD/UPDATE/DELETE flow.
  `Memory._add_to_vector_store` (`memory/main.py:662`) runs, when
  `infer=True`:
  - Phase 1: retrieve up to 10 existing memories (`main.py:713-723`).
  - Phase 2: **one** LLM extraction call with `ADDITIVE_EXTRACTION_PROMPT`
    (`main.py:725-745`; prompt at `configs/prompts.py:468`), parsed for a
    `memory` list of `{"text": ...}` facts (`main.py:751-772`). Every
    emitted event is `"ADD"` — there is no UPDATE/DELETE branch in the
    extraction path.
  - Phase 5: **hash-based dedup only** — md5 of each extracted fact is
    compared against existing + in-batch hashes (`main.py:785-803`); no
    LLM dedup decision.
  - If extraction returns an empty/invalid list, `extracted_memories =
    []` and the function **stores nothing** in the vector store (it saves
    the raw messages to a session log and returns `[]`, `main.py:769-772`).
- **`search()` is hybrid** (`main.py:1335`): semantic (vector) +
  BM25 keyword (`main.py:1356`) + entity boosts (`main.py:1370`), fused
  and ranked by `score_and_rank` (`utils/scoring.py:60`), returning a
  fused `score`.
  - **On this install (Chroma + no spaCy/BM25) it degrades to pure
    semantic:** `ChromaDB` does not implement `keyword_search`, so it
    inherits the base default that **returns `None`** (`vector_stores/
    base.py:60`), and `extract_entities` **returns `[]`** when spaCy is
    unavailable (`utils/entity_extraction.py:145`; the run logs
    `Failed to load spaCy ... Install it with: pip install mem0ai[nlp]`).
    So `bm25_scores = {}` and `entity_boosts = {}`, and `search()`
    ranks on the semantic score alone — but it is still Mem0's own
    (fused-shaped) score, not a raw distance.

## 2. Diagnosis of the earlier `infer=True` silent drop

**Classification: designed behavior of the OLD (pre-2.0.0) Mem0, NOT a
failure on the installed 2.0.0.** `infer=True` works correctly on
`mem0ai==2.0.0` with both extraction models tested.

**Method.** A scratch-user diagnostic called `add(messages, user_id=…,
infer=True)` on profile-like and conversation-like inputs, once with
`qwen2.5:7b` (Ollama — the config that the provider comment blamed for
storing nothing) and once with `gpt-4o` (Azure), recording the raw
extraction output, parse result, events, and stored records.

**Evidence (both models stored facts):**

| Model | input | events | stored |
|---|---|---|---|
| qwen2.5:7b | profile | `[ADD, ADD, ADD]` | 3 ("User's name is Alex Carter", "User prefers Python and VS Code", "User likes concise answers") |
| qwen2.5:7b | conversation | `[ADD, ADD]` | +2 (→5 total) |
| gpt-4o | profile | `[ADD, ADD, ADD]` | 3 |
| gpt-4o | conversation | `[ADD]` | +1 (→4 total) |

Both models produced valid JSON that parsed into a non-empty `memory`
list, and the facts landed in ChromaDB. So the "silent drop" is **not**
reproducible on 2.0.0.

**Why it happened before.** The provider's `infer=False` comment (and
the drop it describes) predates the `mem0ai==2.0.0` pin (git history:
`mem0ai` → `>=1.0.11` → `>=2.0.0` → `==2.0.0`). Under the pre-2.0.0
**two-pass** flow, the LLM made a separate ADD/UPDATE/DELETE *dedup
decision*, and small local models frequently produced output that path
couldn't use — merging or dropping semantically-similar cross-trial
content and storing 0 new records. The 2.0.0 single-pass ADDITIVE flow
(one extraction call, hash-only dedup) removed that failure mode.
Ruling out the other candidate causes on 2.0.0:
- *extraction model output invalid/empty*: no — both models produced
  parseable non-empty output.
- *dedup dropping new content*: no — hash dedup only drops byte-identical
  repeats, and distinct facts were all stored.
- *cross-user/cross-trial scoping*: no — the scratch user's collection
  held exactly the extracted facts.

The `kernel` mode still deliberately uses `infer=False` — not because
`infer=True` is broken, but because the kernel gates (not Mem0) must
control what is stored in that mode.

## 3. Native mode design

Config (`memory.mem0.mode`, in `config.yaml` + `config.yaml.example`):

```yaml
memory:
  mem0:
    mode: "kernel"   # or "native"
```

**Writes** (`Mem0Provider.add_memory`): native passes `infer=True` and a
Mem0 **message list**. `ConversationExtractor` (native mode) passes the
user + assistant turns as a `mem0_messages` list in metadata, which the
provider forwards as the message list (matching how Mem0 is normally
used); profile/task writes wrap their content as a single user message.
The call is scoped in `capture_extraction_usage(trial_id)` so extraction
tokens are attributed (see §4).

**Retrieval** (`Mem0Provider._retrieve_native`): native calls
`client.search(query, filters={"user_id": …}, top_k=k)` with Mem0's
default threshold and rerank, returning Mem0's own `score` (surfaced as
both `score` and `similarity`) and memory id in the normalized result
shape. No `get_all()`, no raw-Chroma probe, no cross-agent sharing
filter (native Mem0 has no sharing concept — all agents share one
`user_id`).

**Gates** (`MemoryManager`): native mode is detected once in `__init__`
(`_mem0_native_mode`, read from `provider.mode`). Two helpers,
`_adaptive_gate_active()` / `_static_gate_active()`, fold the native
check into the flag check, and the `address_request` add/retrieve
branches consult them — so **every** gate branch (novelty on add;
similarity/redundancy on retrieve; adaptive or static) is bypassed in
native mode regardless of the flags. A **startup WARNING** fires if any
gating flag is on while in native mode. The `ContextInjector` injector
gate and empty-retrieval recording use the same native check, so no
injector gate runs either.

**Relevance filter** (`ContextInjector.inject`): the injector's
`relevance_threshold` filter is **skipped** in native mode. Mem0's score
is real in native mode, so applying the kernel relevance cutoff would
make the filter start acting — which off-the-shelf Mem0 does not do. The
injector's formatting, `max_injected_memories`, and `max_memory_tokens`
budget still run, so the injection format and budget match across
conditions.

## 4. Extraction token capture

Mem0's extraction LLM calls (inside `add(infer=True)`) bypass the AIOS
`LLMAdapter`, so their tokens are not captured by the normal
`Syscall.set_token_usage` path. `aios/memory/mem0_extraction_tokens.py`
captures them:

- **Wrapper.** `wrap_client_llm(client)` wraps the Mem0 client's
  `llm.generate_response` (the single method Mem0 calls per extraction).
  Idempotent, and inert unless a capture scope is active — so it is safe
  in kernel mode too (only native mode opens a scope). Chosen over a
  LiteLLM callback because it works for any Mem0 LLM provider whose
  response carries usage and does not depend on LiteLLM internals.
- **Attribution.** `capture_extraction_usage(trial_id)` is a context
  manager (backed by a `ContextVar`) opened around the `client.add`
  call; the wrapper accumulates per-call usage into it. Concurrent adds
  on different threads/tasks do not cross-contaminate (ContextVar).
- **Surfacing.** The captured dict is stashed on the provider
  (`_last_extraction_usage`), attached to the memory syscall by
  `MemoryManager.address_request`
  (`Syscall.set_extraction_token_usage`), and surfaced in the syscall
  result as `extraction_token_usage` (sibling of `token_usage`). A
  `MEM0_EXTRACTION_USAGE` line is logged per add.
- **Estimates.** When the provider's response carries no usage object
  (Ollama does not), a ~4-chars/token estimate is recorded from the
  prompt messages + completion, flagged `estimated: True`.
- **Embeddings out of scope** (noted): Mem0 also makes embedding calls;
  those are not tokenized here. `embedding_call_count` is reserved in the
  usage dict but not populated.

## 5. Live smoke test

`mode: native`, gating flags off; kernel restarted; harness run
`--method kernel_shared --users 1 --interactions-per-user 2
--assistant-model qwen2.5:7b:ollama`. Pilot log preserved at
`kernel.log.st3_native_smoke_20260929_173533`. Config restored
byte-identical afterward; scratch collection + results removed.

Confirmed:

- **Extracted facts stored, not raw content:** `total_stored_for_user`
  grew 3 → 8 → 16 across the profile/task/conversation writes (multiple
  extracted facts per write), and the harness logged
  `Mem0 diagnostic: found 3 results ... after ProfileAgent write`.
- **Extraction tokens captured:** `MEM0_EXTRACTION_USAGE ... prompt=8503
  completion=94 total=8597 calls=1 estimated=True` (per add;
  `estimated=True` because Ollama gives no exact usage — correctly
  flagged).
- **Retrieval returned Mem0 scores:** `retrieve(native search)` lines and
  injected-memory similarities of `0.9761`, `0.9351`, `0.7794`
  (differentiated Mem0 fused scores, not `None`).
- **Injection happened:** `Injected 8 memories (0 own + 8 shared)` with
  `injection_status: confirmed`.
- **Zero gate lines:** no `novelty gate:` / `static novelty gate:` /
  `retrieve gate:` / `Injection gate for agent=` line; INJECTOR_TRACE
  shows `candidates=8 after_gate=8 after_relevance=8` (gate skipped AND
  relevance filter skipped — all 8 kept despite real Mem0 scores).
- `trial_id=None` on the extraction lines: the profile/task writes (SDK
  agents) and the ConversationExtractor daemon do not thread a trial_id
  onto the write path. Attribution to a real trial_id works when the
  caller supplies one in the add metadata (unit-tested); wiring the
  harness write path to pass trial_id is out of scope here.

## 6. Mem0 defaults changed

None. Native mode uses Mem0's defaults for `add(infer=True)` and
`search()` (default threshold, default rerank). The only kernel-side
choices are which provider methods are called (`add(infer=True)` /
`search()`), the single-`user_id` scope, the gate bypass, and the
relevance-filter skip — all documented above.

## Open decision

**(h) Extraction model.** Native mode uses whatever LLM is configured
under `memory.mem0.mem0.llm` for extraction (currently `qwen2.5:7b` via
Ollama). Options for the `mem0_native` baseline:
- a single fixed extraction model for all runs (comparable extraction
  quality across the models-under-test; but not "what a user of model X
  would get"),
- the model under test (each condition extracts with its own model — the
  most faithful "off-the-shelf" reading, but extraction quality then
  varies with the model),
- Mem0's recommended default (e.g. a GPT-4o-class model — Mem0's own
  guidance, decoupled from the model under test).

Recommendation deferred to the benchmark owner; the diagnosis (§2) shows
all three are viable on 2.0.0 (qwen and gpt-4o both extract cleanly), so
this is a comparability choice, not a feasibility one.

---

## Follow-up

Record-only analyses plus one fix to Subtask 3's own token-capture code.

### 1. `infer=False` comment vs Mem0 pin dates

| Event | Commit | Date |
|---|---|---|
| `infer=False` first introduced in `providers/mem0.py` | `3ceea6c` ("bypass mem0 search scoring with user-scoped get_all retrieval") | **2026-06-28** |
| `mem0ai` unpinned → `>=1.0.11` | `b0a5a6b` | 2026-04-06 |
| `>=1.0.11` → `>=2.0.0` | `4a90dcc` | **2026-04-25** |
| `>=2.0.0` → `==2.0.0` | `61fbfa6` | 2026-09-28 |

**Correction to §2's framing.** `infer=False` (2026-06-28) was
introduced **after** the `>=2.0.0` pin (2026-04-25) — so the installed
Mem0 was already **2.0.0-family** when `infer=False` landed, and the
commit message is about **search scoring** ("bypass mem0 search scoring
with user-scoped get_all retrieval"), i.e. the *retrieval* path, not a
write-side extraction failure. So the earlier "old two-pass flow" story
in §2 is not supported by the write-side commit history: the operative,
documented reason `infer=False` exists is the **retrieval** score
problem (Mem0's `search()` fused/clamped score was unusable for the
kernel gates), and storing raw content via `infer=False` was the
companion write-side choice. The §1.4/§2 "designed 2.0.0 behavior"
conclusion stands (infer=True works on 2.0.0); the "pre-2.0.0" attribution
is withdrawn.

### 2. Accumulating-scenario reproduction (5× `add(infer=True)`)

Scenario: 5 successive adds for one scratch user — 3 near-duplicate
profile variants (small changes), then 2 conversation turns that restate
known facts and add one new fact each. Per-call stored count:

**qwen2.5:7b** (Ollama):

| call | events | new stored | total |
|---|---|---|---|
| 1 (base profile) | 2×ADD | Python, concise | 2 |
| 2 (near-dup +VS Code) | 2×ADD | VS Code, concise(dup) | 4 |
| 3 (near-dup +dark mode) | 3×ADD | name, concise(dup), dark mode | 7 |
| 4 (restate + Friday) | 3×ADD | Friday, dark mode(dup), Python+concise(dup) | 10 |
| 5 (restate + pytest) | 1×ADD | pytest | 11 |

**gpt-4o** (Azure):

| call | events | new stored | total |
|---|---|---|---|
| 1 (base profile) | 3×ADD | name, Python, concise | 3 |
| 2 (near-dup +VS Code) | **0** | — (all already known) | 3 |
| 3 (near-dup +dark mode) | 1×ADD | VS Code + dark mode | 4 |
| 4 (restate + Friday) | 1×ADD | Friday deadline | 5 |
| 5 (restate + pytest) | 1×ADD | pytest | 6 |

**Classification:**
- **qwen2.5:7b — no decline; hash-dedup-only.** It re-extracts known
  facts as paraphrases every call, and the md5 hash dedup only catches
  byte-identical repeats, so paraphrase-duplicates accumulate (store
  reaches 11). This is neither a failure (all new facts *are* stored)
  nor "declining known facts" — it is Mem0's ADD-only pipeline plus a
  weak local extractor that does not use the existing-memories context
  to suppress re-statements.
- **gpt-4o — designed behavior (LLM declines already-known facts).**
  Given the existing-memories block in `ADDITIVE_EXTRACTION_PROMPT`,
  gpt-4o emits **0** memories on call 2 (everything already stored) and
  only the genuinely-new facts on calls 3–5. Store grows to 6.
- **Neither reproduces the original "0 records silently" drop.**
  gpt-4o's call-2 zero-extraction is a **correct decline** (the facts
  were already stored), not a lost write. Across both models, **no valid
  NEW fact was ever dropped.** So the historical drop is not reproducible
  on the installed 2.0.0 with either extraction model — consistent with
  §2's conclusion, now also under the accumulating condition.
- **Implication:** with a weak local extractor (qwen) native mode
  accumulates paraphrase-duplicates; with a strong extractor (gpt-4o) it
  self-limits. This is relevant to open decision (h) — the extraction
  model materially changes native-mode store growth.

### 3. Skipped-test-file regression check (current vs `a75176e`)

Ran all four files on the current commit and on `a75176e` (pre-Subtask-3,
via a `git worktree` with the current `config.yaml` copied in). Per-file
outcome, identical on both commits:

| File | Result (both commits) | Cause |
|---|---|---|
| `test_mem0_provider.py` | 7 ERRORS | `fixture 'manager' not found` — a broken/missing pytest fixture in that file; **live-Mem0** test, unrelated to Subtask 3 |
| `test_mem0_cross_agent_retrieval.py` | 8 PASS on current | (see note) |
| `test_user_id_scoping_integration.py` | 1 FAIL (`test_conversation_stored_under_correct_user_id`) | `MockMemoryManager` has no `address_request` — the mock predates the ConversationExtractor Route B rewiring (a pre-a75176e subtask) |
| `test_user_id_scoping_preservation.py` | 1 FAIL (`test_p4_extractor_stores_under_effective_user_id`) | same `MockMemoryManager` cause |

**No regression from Subtask 3.** Every test that passes on `a75176e`
still passes on the current commit. The two `test_user_id_scoping_*`
failures and the seven `test_mem0_provider` errors are **identical on
both commits** (pre-existing; mock/fixture issues, not caused by Subtask
3). Note: two `test_mem0_cross_agent_retrieval` tests *appeared* to fail
on the `a75176e` worktree only because it ran the OLD injector code
against the CURRENT `adaptive_policy.enabled: true` config (the adaptive
gate emptied injection); they PASS on the current commit and PASS in
isolation, so they are not a regression. No fix was needed. (`live`
services: `test_mem0_provider.py` needs a working Mem0 add pipeline / the
missing fixture; it was not runnable regardless of commit.)

### 4. Token accounting

**Ollama estimate method.** When the provider surfaces no usable token
count, `mem0_extraction_tokens._estimate_tokens` uses a tokenizer-free
approximation: `max(1, len(text) // 4)` (≈4 characters per token), summed
over the prompt messages' concatenated content and the completion string,
and the resulting call is flagged `estimated: True`. No model tokenizer
is loaded for the estimate (kept dependency-free).

**Fix to Subtask 3's wrapper (exact usage now captured).** The original
Subtask-3 wrapper wrapped `LLM.generate_response`, but Mem0's LLM classes
return only the **completion string** from that method and discard the
raw provider response (which carries `usage`) — so exact usage was never
found and EVERY native add was flagged `estimated=True` (verified: a
gpt-4o Azure add reported `prompt=8471 ... ESTIMATED=True`). Fixed by
wrapping **one level deeper** — the underlying provider client's
completion call, which does carry usage:
- OpenAI / Azure: `llm.client.chat.completions.create` → `response.usage`
  (`prompt_tokens` / `completion_tokens`).
- Ollama: `llm.client.chat` → `prompt_eval_count` / `eval_count`.
The `generate_response` wrapper is kept as an **estimate fallback** that
only fires when the deeper wrapper recorded nothing for that call (so an
unrecognized provider still yields a flagged estimate). After the fix, a
gpt-4o Azure native add reports **`ESTIMATED=False`** with exact usage.

**gpt-4o Azure exact-usage confirmation** (`estimated=False`):

| add | store before | exact prompt | completion | total | estimated |
|---|---|---|---|---|---|
| 1 | 0 | 7678 | 47 | 7725 | **False** |
| 2 | 1 | 7735 | 146 | 7881 | **False** |
| 3 | 6 | 7852 | 46 | 7898 | **False** |

**Prompt-token breakdown (~7.6–7.9K per add; tiktoken cl100k_base):**

| component | tokens | scales with |
|---|---|---|
| fixed `ADDITIVE_EXTRACTION_PROMPT` (system) | **7606** (constant) | nothing — dominant fixed cost |
| new input messages | ~10–30 | input size |
| existing-memories context + scaffolding (user prompt) | ~51 → ~88 → ~217 | **store size** (0 → 1 → 6 memories) |

So ~**96–99%** of the extraction prompt is the fixed 7.6K system prompt;
the existing-memories context is the only part that grows with the store
(≈51 tokens at empty, ≈217 at 6 memories — roughly linear in memory
count). The earlier `estimated=True` value (≈8471) over-counted the fixed
prompt because `chars//4` overestimates it; the exact count (7606 fixed)
is ~10% lower. **Embedding calls remain out of scope** (Mem0 also embeds
each extracted fact; not tokenized here — `embedding_call_count` is
reserved but unpopulated).

### 5. Deferral: `trial_id=None` on extraction usage

All native-mode extraction usage is currently recorded with
`trial_id=None`. The profile/task writes come from the SDK agents and the
conversation writes from the `ConversationExtractor` daemon thread —
neither threads the benchmark `trial_id` onto the write path (the write
path has no request envelope; consistent with the novelty-gate write
path, which also has no trial_id). The capture plumbing already accepts a
`trial_id` (unit-tested: an add whose metadata carries `trial_id` is
attributed correctly), so this is a wiring gap, not a capture gap.
**Per-trial attribution of extraction tokens is deferred to the
write-request-context subtask** (which threads a request/trial context
onto writes); until then, native-mode extraction usage is captured and
logged per add (`MEM0_EXTRACTION_USAGE`) but keyed `trial_id=None`.

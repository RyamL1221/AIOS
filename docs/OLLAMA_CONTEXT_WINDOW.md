# Ollama Context Window (num_ctx) — Silent Truncation Fix

**Subtask 5.** Ollama silently defaults its context window (`num_ctx`) to
**2048 tokens** and TRUNCATES any longer prompt WITHOUT raising an error.
That silently corrupted local-model calls in AIOS. This change sets the
context window explicitly and consistently for every local Ollama call
path, verifies it end to end, and adds a guard against a stale installed
Cerebrum SDK.

> **Behavior change (read this first).** Unlike the previous no-behavior-
> change subtasks, this DOES change behavior for **every local-model
> condition**: local models now see the FULL prompt instead of a
> 2048-token truncation. The clearest observable effect is in native
> Mem0 mode (see §6): qwen's fact-extraction now deduplicates like
> gpt-4o instead of blindly accumulating near-duplicates. See §7 for the
> precise scope and what it does / does not mean for prior results.

## 1. Confirmation of the bug

Environment (this machine):

- `ollama version is 0.34.4`
- Model context maxima (`ollama show`): `qwen2.5:7b` = **32768**,
  `llama3.1:8b` = **131072**, `nomic-embed-text` = **2048**.
- Ollama default `num_ctx` when unset = **2048**.

Direct proof from `~/.ollama/logs/server.log` (native-mode checks,
2026-09-29 17:07–18:37):

```
level=WARN ... msg="truncating input prompt" limit=2050 prompt=8044 keep=4 new=2050
```

- **20** such `truncating input prompt` events, all with `limit=2050`.
- Truncated prompt sizes ranged **8014–8628** tokens → cut to **2050**
  (~75% of the extraction prompt discarded).
- Context slots observed: `n_ctx_slot = 2048` (1336×), `4096` (132×).

## 2. Call-path inventory

Every local Ollama call path and how each now receives `num_ctx`:

| # | Path | Location | How num_ctx is applied |
|---|------|----------|------------------------|
| 1 | Assistant chat (LiteLLM) | `aios/llm_core/adapter.py` `_get_model_response` | For `ollama/*` model strings, `completion_kwargs["num_ctx"]` is set; LiteLLM forwards it into the Ollama request options. |
| 2 | Mem0 native extraction | `mem0/llms/ollama.py` `OllamaLLM.generate_response` → `client.chat` | mem0's `OllamaConfig` does not expose `num_ctx`, so the client's `chat` is wrapped to inject `options.num_ctx`. |
| 3 | Mem0 embedder | `mem0/embeddings/ollama.py` `OllamaEmbedding.embed` → `client.embed` | The client's `embed` is wrapped to inject `options.num_ctx`, capped at the embed model's own maximum (nomic-embed-text → 2048). |

The mem0 model classes cannot carry `num_ctx` through config, so we wrap
the underlying `ollama.Client` methods — the same deeper-client wrapping
precedent already used for extraction-token capture
(`aios/memory/mem0_extraction_tokens.py`).

## 3. Earlier exposure (record-only analysis)

Three surfaces were analyzed against historical logs and the stored
memory corpus. **Only native extraction was actually affected.**

### (A) Assistant chat — NOT affected
Correlating `Calling litellm.completion for model: ollama/*` with the
next `Model usage: prompt_tokens=N`:

| Log | Ollama calls | mean prompt tok | max prompt tok | ≥1900 tok |
|-----|--------------|-----------------|----------------|-----------|
| `kernel_tuned_run.log` | 2095 | 206 | 440 | 0 (0%) |
| `kernel_adaptive_run.log` | 301 | 199 | 353 | 0 (0%) |

Injected memory was capped at `max_memory_tokens` and the benchmark
chats are single-turn, so prompts stayed far below 2048. (Azure/gpt-4o
prompts >2100 tokens exist but Azure carries a 128K context — not
Ollama, not truncated.)

### (B) Native Mem0 extraction — AFFECTED (diagnostic runs only)
The 20 truncation events (§1) all fall in the Subtask 3/4 native-mode
diagnostic window.

**Log coverage caveat (evidence honesty).** The surviving Ollama server
logs cover only **2026-08-24 → 2026-09-29** (`server-2.log` starts
2026-08-24; `server.log` runs 2026-09-26 → 2026-09-29). Within that
window, `server-2.log` has **zero** truncation events. The
prior-paper/benchmark runs (**May–July 2026**) predate every surviving
Ollama log, so there is **no direct log evidence** for them either way.
Those runs are judged **unaffected by inference, not by direct evidence**:
they ran in kernel mode (`infer=False`), which stores raw text and never
invokes the extraction LLM, and their kernel-side Ollama prompts are
comparable in size to the Aug–Sep kernel-mode prompts measured in (A)
(mean ~200 tok, max 440), all far below the 2048 cap. So the ~75%
extraction-prompt loss is confined to the Aug–Sep native-mode
diagnostics; the May–July benchmark data is inferred-clean, not
log-proven-clean.

### (C) Embeddings — NOT affected
Across **685** stored memories (`.mem0/chroma`), the `data` field:
mean ≈ 695 est. tokens, **max ≈ 1388**, and **0.00%** exceed 2048 tokens.
No stored memory was long enough to be truncated at embed time (1325
embed calls, no embed truncation warnings).

## 4. Chosen setting & resource impact

Config key (new): `llms.context_window` (default **16384**).

```yaml
llms:
  context_window: 16384   # explicit Ollama num_ctx (local models only)
```

- 16384 covers the ~8K native-extraction prompt with headroom and stays
  within qwen2.5:7b (32768) and llama3.1:8b (131072).
- The embedder is capped at the embed model's own maximum
  (`nomic-embed-text` → 2048); asking for more than a model supports is
  pointless and would be clamped by Ollama anyway.
- A non-positive value disables the explicit setting (falls back to
  Ollama's own default) — the documented escape hatch.
- Ignored for non-Ollama backends (OpenAI/Azure/etc. carry their own
  context limits).

Feasibility on this 16 GB machine (`ollama ps`):

| Model | num_ctx | Resident size | Processor |
|-------|---------|---------------|-----------|
| qwen2.5:7b | 16384 | 5.6 GB | 100% GPU |
| llama3.1:8b | 16384 | 7.0 GB | 100% GPU |
| nomic-embed-text | 2048 | (embed) | — |

16384 is feasible; no smaller fallback was needed.

## 5. Implementation

- **`aios/llm_core/ollama_context.py`** (new): single source of truth.
  - `get_ollama_num_ctx()` — reads `llms.context_window` (default 16384;
    `<=0` → `None` = disabled; non-int → default with a warning).
  - `get_embed_num_ctx(model)` — same value, capped at
    `EMBED_MODEL_MAX_CTX` (nomic-embed-text → 2048).
  - `wrap_mem0_client_num_ctx(client)` — wraps the client's Ollama `chat`
    (extraction) and `embed` calls to `setdefault("num_ctx", …)` in
    `options`; idempotent (`_aios_num_ctx_wrapped` marker); no-op when
    disabled or on non-Ollama clients.
- **`aios/llm_core/adapter.py`** — imports the helper; in the LiteLLM
  branch of `_get_model_response`, `ollama/*` models get `num_ctx` in
  `completion_kwargs`. Logs the effective `num_ctx` per Ollama model at
  startup.
- **`aios/memory/providers/mem0.py`** — `Mem0Provider._wrap_client_num_ctx`
  is called at all three client-creation points: `initialize()` (default
  client), `_get_client_for_user()` (per-user clients, which serve native
  add/retrieve), and after `sync_llm_from_query()` swaps the LLM.
- **`aios/config/config.yaml` + `config.yaml.example`** — `context_window:
  16384` added under `llms:` (kept in sync).

## 6. Verification (live)

- **LiteLLM chat:** `litellm.completion(model="ollama/qwen2.5:7b",
  num_ctx=8192)` → `ollama ps` reported `CONTEXT 8192` (a distinct value
  proves the kwarg is forwarded and honored; the kernel sends 16384).
- **Native extraction:** a native-mode `add_memory` on an 8600-char
  conversation produced **0** truncation events after a fresh log marker,
  and `n_ctx_slot = 16384` appears for the extraction chat (the
  `n_ctx_slot = 2048` entries are the nomic embedder, correctly capped).
- **Native extraction token report (post-fix):** a fresh native qwen add
  logged `MEM0_EXTRACTION_USAGE trial_id=s5tok prompt=10405 completion=164
  total=10569 calls=1 estimated=False` — the reported prompt tokens now
  match the FULL prompt (here ~10.4K for a deliberately large input; a
  typical single-turn extraction prompt is ~7.7K), exact (not estimated),
  instead of the flat **2050** seen before the fix. This is the direct
  before/after token-count confirmation the surviving logs were missing.
- **Embedder:** `client.embed(model="nomic-embed-text", input=<>2048
  tokens>, options={"num_ctx": 2048})` returned a valid 768-dim embedding
  with no truncation warning.
- **Integration:** on a real per-user native client, both
  `llm.client.chat` and `embedding_model.client.embed` carry the
  `_aios_num_ctx_wrapped` marker.
- **Unit tests:** `tests/modules/llm/test_ollama_context_window.py`
  (18 tests, no live Ollama). Full memory suite + new tests + env guard =
  **417 passed, 24 skipped, 0 failed**; the injector golden equivalence
  test is unchanged (3/3).

## 7. qwen accumulating scenario, re-run with the fix

Five near-duplicate paraphrases of the same facts (name, profession,
hobby) stored via native `add_memory(infer=True)`, store count after each:

| Model / condition | #1 | #2 | #3 | #4 | #5 |
|-------------------|----|----|----|----|----|
| qwen — truncated (old, 2048) | 2 | 4 | 7 | 10 | 11 |
| **qwen — with fix (16384)** | **2** | **2** | **2** | **2** | **3** |
| gpt-4o (never truncated, ref) | 3 | 3 | 4 | 5 | 6 |

**qwen now DECLINES known/duplicate facts like gpt-4o.** With the full
context, Mem0's extraction step can see the already-stored memories and
returns "no new facts" for paraphrases, instead of treating each one as
novel. The old linear accumulation (2→11) was a direct artifact of the
truncation hiding existing memories from the extraction prompt.

## 8. Scope of the behavior change

- **This changes behavior for every local-model condition going forward**
  — local models now receive full prompts. Native-mode dedup improves
  markedly (§7); assistant chat and embeddings are unchanged in practice
  because their inputs were already under 2048 tokens (§3).
- **It does NOT retroactively invalidate prior benchmark/paper numbers**,
  but note the evidence basis (§3B): the May–July 2026 runs predate every
  surviving Ollama log, so they are judged unaffected **by inference**
  (kernel mode = `infer=False`, no extraction; their kernel-mode Ollama
  prompts are comparable in size to the Aug–Sep prompts measured at mean
  ~200 / max 440 tokens, all under 2048), **not by direct log evidence**.
  The only truncation actually on record was in Aug–Sep native-mode
  diagnostics that never fed results.
- The fix is still correct and necessary: native mode is a supported mode,
  and any future longer prompt or longer stored memory would otherwise be
  silently truncated.

## 9. Stale-SDK guard (companion change)

The Cerebrum SDK is installed as a plain (non-editable) copy from the
sibling `../Cerebrum` checkout, so checkout edits do not propagate until
reinstall. `tests/environment/test_cerebrum_sdk_consistency.py` hashes every
installed `cerebrum` `.py` against its checkout counterpart and fails with

```
pip install ../Cerebrum --no-deps --force-reinstall
```

on any drift (skips with a stated reason when the checkout is absent;
ignores iCloud `foo 2.py` duplicates and `__pycache__`).

## 10. Notes

- `~/.ollama/logs/server.log` contains harmless verification markers
  (`NUMCTX_VERIFY_*`, `NATIVE_NUMCTX_*`, `EMBED_NUMCTX_*`) left by the
  live checks; they are log annotations only.
- Config was not switched out of `mode: kernel` for any of this work
  (native verification used an in-process provider instance).

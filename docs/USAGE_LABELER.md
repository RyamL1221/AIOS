# Answer-to-Memory Usage Labeler (Subtask 9)

The usage labeler produces the **"was this memory used?"** signal the gate
learner depends on: for every memory injected into a chat prompt, it
labels whether the assistant's response actually drew on it. The labeler
is a pure **observer** — it runs after the response, off the request path,
and never changes prompts, responses, gate decisions, or injected content.

Implementation: `aios/memory/learner/usage.py` (`UsageLabeler`,
`UsageLabelerRunner`). Labels are emitted as a new `usage` episode event
(`aios/memory/learner/episodes.py`), joined to the `injection` and
`response` events by shared `run_id` + `trial_id`.

## Method

Per injected memory, two model-free-ish signals:

- **Semantic score** — the maximum cosine between the memory's text and
  each SENTENCE of the response, using the SAME MiniLM model the
  redundancy gate already loads (`MemoryManager._get_redundancy_model`);
  no new model is loaded. Catches paraphrase / semantic reuse.
- **Lexical score** — the fraction of the memory's DISTINCTIVE tokens
  (names, tools, languages, numbers, other non-stopword content words)
  that also appear in the response, normalized by the memory's
  distinctive-token count. Catches verbatim reuse of a specific
  name/tool/number the embedding might smooth over. Boundary punctuation
  is stripped so `Python.` matches `python`, while internal punctuation
  in versions/tools (`3.11`, `gpt-4o`, `c++`) is preserved.

**Label:** `used = semantic >= u_sem OR lexical >= u_lex`, with thresholds
from `memory.usage_labeler.{semantic_threshold, lexical_threshold}`.

The prompt is **never modified** to ask the model to cite memories (that
would change the responses being measured). Empty response or no
injections → no labels, no error.

### Wiring

`SyscallExecutor` calls `UsageLabelerRunner.label_async(...)` after each
chat response; it spawns a daemon thread (like the ConversationExtractor)
so response latency is unchanged, and emits one `usage` episode event per
trial: `labels: [{memory_id, semantic, lexical, used}]` plus the
thresholds and `labeler_version`. The injected `{id, text}` list reaches
the runner via a `diagnostics["injected_texts"]` key the injector
populates. Internal log messages go to the `usage_labeler` logger (NOT
under `aios.*`, so the gate-policy golden capture is unaffected). Config:
`memory.usage_labeler.enabled` (default true) + the two thresholds, in
sync across `config.yaml` and `config.yaml.example`.

The fold tool (`scripts/episodes.py`) reports a `used` count and a
`use_ratio` (used / injected) per trial.

## Validation design

`scripts/validate_usage_labeler.py` builds (memory, response) pairs from
the data-collection episode logs by joining the `injection` (memory
text), `response` (response text), and `usage` (labeler scores) events;
`memory_type` is derived from the MemoryFormatter prefix on the injected
text (`User profile:` → profile, `Current task context:` → task_context,
else conversation). Each pair is labeled by a **GPT-5.4 judge**
(`gpt-5.4:azure`, temperature 0) with a fixed strict prompt asking whether
the response used the SPECIFIC information in the memory (yes/no + a
one-line reason), via the kernel `/query` endpoint (model-only; no
memory). The judge label is ground truth; the labeler's `used` at a given
`(u_sem, u_lex)` is the prediction. We sweep the thresholds and choose the
`(u_sem, u_lex)` that maximizes overall F1.

**Sample: 429 (memory, response) pairs** across three models, stratified
by model and memory_type — above the ≥300 requirement.

## Data-collection runs

Collected with `gate_policy.mode: none`, kernel Mem0 mode, episode
logging + labeler on, method `kernel_shared`. Episode logs preserved at
`logs/episodes/<run_id>.jsonl`; kernel logs saved as `kernel.log.s9_*`.

| run_id | model | users × interactions | usage pairs |
|--------|-------|----------------------|-------------|
| `s9_data_gpt4o`   | gpt-4o      | 2 × 5 | 69 |
| `s9_data_gpt4o_b` | gpt-4o      | 2 × 8 | 110 |
| `s9_data_qwen`    | qwen2.5:7b  | 2 × 5 | 77 |
| `s9_data_qwen_b`  | qwen2.5:7b  | 2 × 8 | 134 |
| `s9_data_llama`   | llama3.1:8b | 2 × 5 | 39 |
| **total** | | | **429** |

The llama3.1:8b run yielded fewer pairs: 5 of its 10 trials failed in the
harness's synthetic-data generator (llama's JSON output intermittently
fails to parse — a synthetic-data-generation / harness cost, and
llama3.1:8b also intermittently returns an empty response through the
kernel's LiteLLM→Ollama path, a pre-existing behavior not introduced by
this subtask). The 5 successful trials still contributed 39 judged pairs.

## Agreement and chosen thresholds

The labeled sample is saved as `tests/fixtures/usage_labels.jsonl`
(one row per pair: `{model, memory_type, memory_text, response_text,
semantic, lexical, judge_label}`).

**Chosen thresholds (max overall F1): `u_sem = 0.20`, `u_lex = 0.10`.**

| stratum | n | judge-pos | precision | recall | F1 | Cohen κ |
|---------|---|-----------|-----------|--------|----|---------|
| **overall** | 429 | 425 (99.1%) | 0.993 | 1.000 | **0.996** | 0.398 |
| gpt-4o | 179 | 179 | 1.000 | 1.000 | 1.000 | 0.000 |
| qwen2.5:7b | 211 | 208 | 0.990 | 1.000 | 0.995 | 0.496 |
| llama3.1:8b | 39 | 38 | 0.974 | 1.000 | 0.987 | 0.000 |
| profile | 159 | 158 | 1.000 | 1.000 | 1.000 | 1.000 |
| conversation | 100 | 100 | 1.000 | 1.000 | 1.000 | 0.000 |
| task_context | 170 | 167 | 0.982 | 1.000 | 0.991 | 0.000 |

**At the chosen point: precision 0.993, recall 1.000, F1 0.996.**

### Base-rate caveat (important)

The GPT-5.4 judge labeled **99.1% of pairs as "used"**. On this benchmark
the injected memory sets are small (2–12 memories), highly relevant, and
the assistant produces long, personalized responses that concretely
reference nearly all of them — so "used" is genuinely the common case,
even under a strict judge prompt. Consequently:

- F1 is **base-rate-dominated**: it stays 0.96–0.996 across a wide
  threshold range, and the F1-maximizing point is the low `(0.20, 0.10)`
  that predicts "used" broadly (99.8% predicted-positive), matching the
  judge's base rate.
- Cohen's κ is modest overall (0.398) precisely because the classes are
  so imbalanced — this reflects the data's base rate, not a labeler
  defect. The one stratum with real class separation, **profile**
  (κ = 1.000), the labeler gets exactly right.

The chosen thresholds are reported as the F1-maximizing point per the
subtask; a consumer that wants stronger negative discrimination (fewer
memories marked used) can raise the thresholds — e.g. `(0.45, 0.30)`
still holds F1 = 0.972 (P 0.993 / R 0.953) while lowering predicted-
positive to ~95% — at the documented cost of missing some genuinely-used
memories the judge caught.

## Known blind spots

- **`task_context` not-used cases are not score-separable.** 3 of the 4
  judge negatives are `task_context` memories whose semantic/lexical
  scores (0.573 / 0.713 / 0.768 max-of-the-two) sit squarely inside the
  positive distribution (positives' median max-score ≈ 0.625). When a
  task-context memory shares topic with the response but the response
  doesn't use its SPECIFIC content, the surface signals cannot tell it
  apart from genuine use. `task_context` κ is therefore 0.
- **Tone/style profile facts** ("prefers concise answers") are the
  anticipated blind spot for the semantic/lexical signals — a response
  can obey a style directive without lexical overlap or high sentence
  cosine. In this sample the profile stratum happened to be cleanly
  labeled (κ = 1.0), but the style-obedience case is exactly the kind of
  "used-without-surface-overlap" the current signals can miss, and should
  be watched as the learner consumes these labels.

## Decision (g) distributions (measure only)

From the data-collection episode logs, per model. **Proposals only** —
not applied to any gate here.

**Retrieve-gate query-to-memory similarity** (the provider's raw cosine,
computed regardless of gate mode):

| model | n | p10 | p30 | p50 | p70 | p90 | proposed 5-pt grid |
|-------|---|-----|-----|-----|-----|-----|---------------------|
| gpt-4o | 234 | 0.462 | 0.471 | 0.503 | 0.526 | 0.575 | [0.46, 0.47, 0.50, 0.53, 0.58] |
| qwen2.5:7b | 235 | 0.455 | 0.484 | 0.515 | 0.530 | 0.570 | [0.46, 0.48, 0.51, 0.53, 0.57] |
| llama3.1:8b | 39 | 0.465 | 0.476 | 0.480 | 0.503 | 0.535 | [0.46, 0.48, 0.48, 0.50, 0.53] |

**Redundancy pairwise MiniLM cosine among retrieved candidates** (computed
from the stored memory texts, since the redundancy gate is not running in
`none` mode):

| model | n | p10 | p30 | p50 | p70 | p90 | proposed 5-pt grid |
|-------|---|-----|-----|-----|-----|-----|---------------------|
| gpt-4o | 613 | 0.121 | 0.206 | 0.285 | 0.811 | 1.000 | [0.12, 0.21, 0.28, 0.81, 1.00] |
| qwen2.5:7b | 931 | 0.106 | 0.205 | 0.291 | 0.750 | 0.962 | [0.11, 0.21, 0.29, 0.75, 0.96] |
| llama3.1:8b | 172 | 0.186 | 0.327 | 0.446 | 0.691 | 0.941 | [0.19, 0.33, 0.45, 0.69, 0.94] |

**Write-gate max_sim:** **not measurable in `none` mode** — with gates
off, the novelty probe never runs, so `write` events carry `max_sim =
null` (by design). The write-gate distribution must be read from a gated
run; the Subtask-8 gate-trace figures (gpt-4o novelty max_sim n=322,
p50 ≈ 0.93; qwen n=12) stand as the reference until a fresh gated
collection is run (see `docs/EPISODE_LOG.md`).

## Related files

- `aios/memory/learner/usage.py` — `UsageLabeler` + `UsageLabelerRunner`.
- `aios/memory/learner/episodes.py` — `EpisodeLogger.log_usage`.
- `aios/syscall/syscall.py` — post-response `label_async` hook.
- `aios/memory/context_injector.py` — `diagnostics["injected_texts"]`.
- `runtime/launch.py` — builds the runner (shared MiniLM getter).
- `scripts/validate_usage_labeler.py` — judge labeling + agreement sweep.
- `scripts/episodes.py` — fold tool `used` / `use_ratio` columns.
- `tests/modules/memory/test_usage_labeler.py`,
  `tests/fixtures/usage_labels.jsonl` — tests + regression fixture.

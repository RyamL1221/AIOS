# Answer-to-Memory Usage Labeler (Subtask 9, re-validated in Subtask 10)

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

## Validation design (revised — with known negatives)

The original Subtask-9 validation judged only the labeler's own
positives, so 99.1% of the judged pairs were "used" and every agreement
metric was **base-rate-dominated** (F1 stayed 0.96–1.00 across a wide
threshold range and the F1-max landed at a trivial `(0.20, 0.10)` that
predicts "used" almost always). Subtask 10 rebuilt the validation set to
include **known negatives** so the metrics discriminate:

`scripts/validate_usage_labeler.py` now assembles three pair sources from
the data-collection episode logs (joining the `injection`, `response`,
and `usage` events, with `memory_type` from the MemoryFormatter prefix):

- **`positive`** — an injected memory paired with the response of the
  trial it was injected into (the labeler's own scores from the `usage`
  event). Ground truth = the GPT-5.4 judge label.
- **`diff_user`** (different-user control) — for each response, up to one
  same-`memory_type` memory drawn from a **different user's** pool,
  paired with this response. By construction the response could not have
  used it → **construction label = not-used**.
- **`hard_neg`** — a same-user memory that was NOT injected into this
  trial, paired with this trial's response → **construction label =
  not-used**.

Exact-duplicate memory texts are removed within a trial before sampling.
Constructed-pair (`diff_user` / `hard_neg`) semantic + lexical scores are
recomputed with the same shared MiniLM the labeler uses.

**Ground truth is split by construction:** for the negatives the
**construction label is authoritative** (see the judge-bias check below —
the judge is unreliable on negatives); for the positives the judge label
is used. Thresholds are swept and the `(u_sem, u_lex)` that maximizes
**balanced accuracy** against this truth is chosen.

**Sample: 721 (memory, response) pairs** — 349 `positive`, 315
`diff_user`, 57 `hard_neg` (**372 known negatives**, well above the ≥150
requirement), stratified across the three models and three memory types.

Fixture: `tests/fixtures/usage_labels.jsonl`, one row per pair —
`{model, memory_type, source, memory_text, response_text, semantic,
lexical, construction_label, judge_label}` (`construction_label` is
present on the 372 negatives, `null` on positives).

## Judge-bias check (why construction labels are authoritative)

The different-user controls were labeled by the judge with the **ORIGINAL
lenient prompt** (the one used in Subtask 9: "…draws on, reflects, or is
shaped by the memory's information — including tone/style preferences,
not only verbatim facts"), not the tightened prompt.

> **The judge labeled 99/315 = 31.4% of the different-user controls as
> "used" — memories the response provably could not have drawn on.**

That is **far above 10%**, so the judge is stated plainly to be
**unreliable as ground truth for negatives** under the lenient prompt: it
confuses topical similarity for use. This is exactly why the negatives'
**construction labels** (not the judge) are used as truth in the sweep,
and why agreement is reported against **both** label sets below.

## Agreement and chosen thresholds

**Chosen thresholds (max balanced accuracy vs construction truth):
`u_sem = 0.70`, `u_lex = 0.40`.** These are the shipped config values in
`config.yaml` / `config.yaml.example`.

Metrics: **ROC AUC** is computed on the combined score `max(semantic,
lexical)` via the rank statistic (Mann-Whitney U). Positive class =
"used". `spec` = specificity (true-negative rate). Cohen's κ is reported
only where a stratum has **≥10 of each label**; otherwise marked
**insufficient negatives**.

### vs CONSTRUCTION labels (authoritative — negatives by construction)

| stratum | n | pos | neg | ROC AUC | bal. acc | precision | recall | spec | F1⁺ | F1⁻ | κ |
|---------|---|-----|-----|---------|----------|-----------|--------|------|-----|-----|---|
| **overall** | 721 | 341 | 380 | 0.745 | **0.788** | 0.736 | 0.850 | 0.726 | 0.789 | 0.781 | 0.572 |
| gpt-4o | 293 | 137 | 156 | 0.815 | 0.820 | 0.736 | 0.934 | 0.705 | — | — | 0.629 |
| qwen2.5:7b | 386 | 171 | 215 | 0.701 | 0.778 | 0.730 | 0.789 | 0.767 | — | — | 0.552 |
| llama3.1:8b | 42 | 33 | 9 | 0.439 | 0.465 | 0.771 | 0.818 | 0.111 | — | — | **insufficient negatives** |
| profile | 152 | 78 | 74 | 0.763 | 0.708 | 0.811 | **0.551** | 0.865 | — | — | 0.413 |
| conversation | 203 | 99 | 104 | 0.778 | 0.795 | 0.739 | 0.889 | 0.702 | — | — | 0.588 |
| task_context | 366 | 164 | 202 | 0.862 | 0.829 | 0.716 | 0.970 | 0.688 | — | — | 0.636 |

### vs JUDGE labels (reported because judge "used" rate > 10%)

| stratum | n | pos | neg | ROC AUC | bal. acc | precision | recall | spec | F1⁺ | F1⁻ | κ |
|---------|---|-----|-----|---------|----------|-----------|--------|------|-----|-----|---|
| **overall** | 721 | 493 | 228 | 0.778 | 0.791 | 0.914 | 0.730 | 0.851 | 0.812 | 0.699 | 0.520 |
| gpt-4o | 293 | 174 | 119 | 0.862 | 0.887 | 0.908 | 0.908 | 0.866 | — | — | 0.774 |
| qwen2.5:7b | 386 | 279 | 107 | 0.709 | 0.728 | 0.914 | 0.606 | 0.850 | — | — | 0.359 |
| llama3.1:8b | 42 | 40 | 2 | 0.525 | 0.412 | 0.943 | 0.825 | 0.000 | — | — | **insufficient negatives** |
| profile | 152 | 126 | 26 | 0.848 | 0.641 | 0.943 | **0.397** | 0.885 | — | — | 0.133 |
| conversation | 203 | 140 | 63 | 0.879 | 0.867 | 0.958 | 0.814 | 0.921 | — | — | 0.673 |
| task_context | 366 | 227 | 139 | 0.917 | 0.838 | 0.883 | 0.863 | 0.813 | — | — | 0.672 |

At `(0.70, 0.40)` the labeler reaches **balanced accuracy 0.788** and
**κ 0.572** against the construction truth — real discrimination, not the
base-rate artifact of the original F1-max point. The regression test in
`tests/modules/memory/test_usage_labeler.py` pins the measured balanced
accuracy (0.7884) within ±0.05 and includes a test proving an
always-"used" labeler **fails** the floor (bal. acc ≈ 0.5).

## Known blind spots

- **Profile / tone-style memories are the labeler's weakest class.**
  Against construction truth, profile **recall is 0.551** (bal. acc
  0.708, κ 0.413) — the worst of the three types; against the judge it is
  worse still (recall 0.397). A response can obey a style directive
  ("prefers concise answers") or reflect a profile trait without lexical
  overlap or high sentence cosine, so the surface signals miss it. This
  is the anticipated "used-without-surface-overlap" gap and should be
  watched as the learner consumes these labels.
- **llama3.1:8b has insufficient negatives (9 construction / 2 judge).**
  Its synthetic-data-generation instability (below) produced too few
  judged pairs to form a discriminating negative set, so its per-model
  κ / balanced accuracy are **not trustworthy** and are marked
  accordingly. gpt-4o and qwen2.5:7b are the reliable per-model rows.
- **The judge itself is a blind spot on negatives** — 31.4% false "used"
  on different-user controls (above). Any downstream use of judge labels
  for negative cases must account for this.

## Data-collection runs

Validation pairs come from the Subtask-9 data-collection runs
(`gate_policy.mode: none`, kernel Mem0 mode, episode logging + labeler on,
method `kernel_shared`), preserved at `logs/episodes/s9_data_*.jsonl`
(kernel logs `kernel.log.s9_*`):

| run_id | model | users × interactions |
|--------|-------|----------------------|
| `s9_data_gpt4o`   | gpt-4o      | 2 × 5 |
| `s9_data_gpt4o_b` | gpt-4o      | 2 × 8 |
| `s9_data_qwen`    | qwen2.5:7b  | 2 × 5 |
| `s9_data_qwen_b`  | qwen2.5:7b  | 2 × 8 |
| `s9_data_llama`   | llama3.1:8b | 2 × 5 |

The llama3.1:8b runs yield far fewer pairs: its trials frequently fail in
the harness's synthetic-data generator (llama's JSON output intermittently
fails to parse — a synthetic-data / harness cost) and llama also
intermittently returns an empty response through the kernel's
LiteLLM→Ollama path. Both are pre-existing behaviors, not introduced by
this work.

## Gate distributions for decision (g) — measure only

**Proposals only** — not applied to any gate here.

### Write-gate novelty `max_sim` (static all-pass collection)

`max_sim` is **null in `none` mode** (the novelty probe never runs). To
populate it, one data-collection pass per model was run in **static
all-pass** mode (1 user × 5 interactions): `gate_policy.mode: static`,
`static_thresholds.enabled: true`, method `kernel_shared_tuned`, with
thresholds set to pass everything per each gate's verified comparison
direction —

| gate | comparison | all-pass value |
|------|-----------|----------------|
| novelty | admit iff `max_sim < T` | `T = 0.99` |
| similarity (retrieve) | keep iff `sim >= T` | `T = 0.0` |
| redundancy (retrieve) | drop iff `cos > T` | `T = 1.0` |

**Verification vs a gates-off run** (gpt-4o, same 1×5): store-count
progression was `3,6,9,12,15` (final **15**) with gates off vs
`3,5,7,9,11` (final **11**) in static all-pass. The difference is exactly
the **4 exact-duplicate profile re-writes** (the profile is re-submitted
verbatim each interaction → `max_sim = 1.0`). Gates-off stores them (no
probe); static all-pass **rejects** them because `1.0 < 0.99` is false.
So "all-pass" passes everything **except literal exact duplicates** — an
inherent artifact of the strict-`<` novelty comparison, and a finding in
its own right: **a profile memory can never be re-admitted once stored**,
because verbatim re-submission saturates `max_sim` at 1.0.

Per-model `max_sim` percentiles from the `write` events (1 user × 5
interactions = 15 writes each; the four/three profile re-writes saturate
at 1.0, shown both included and excluded):

| model | n | p10 | p30 | p50 | p70 | p90 | p100 |
|-------|---|-----|-----|-----|-----|-----|------|
| gpt-4o (all) | 15 | 0.604 | 0.908 | 0.923 | 0.956 | 1.000 | 1.000 |
| gpt-4o (excl exact-dups) | 11 | 0.517 | 0.883 | 0.917 | 0.923 | 0.951 | 0.957 |
| qwen2.5:7b (all) | 15 | 0.584 | 0.917 | 0.940 | 0.977 | 1.000 | 1.000 |
| qwen2.5:7b (excl exact-dups) | 11 | 0.509 | 0.864 | 0.937 | 0.940 | 0.964 | 0.980 |
| llama3.1:8b (all) | 15 | 0.616 | 0.788 | 0.840 | 0.867 | 1.000 | 1.000 |
| llama3.1:8b (excl exact-dups) | 12 | 0.583 | 0.777 | 0.827 | 0.840 | 0.867 | 0.872 |

Per memory_type the pattern is consistent: **profile** = first write
`0.0` (nothing to compare), then exact-dups at `1.0`; **conversation** /
**task_context** climb from ~0.5–0.7 (novel first write) to ~0.85–0.98
(later writes echo earlier ones). Genuine (non-exact-dup) novelty mass
sits **~0.5–0.98**. (llama had only one full user — its four prior
attempts failed synthetic-gen, per above — so its n is the same 15 but
from a single session.)

Episode logs: `logs/episodes/s10_novelty_{gpt4o,qwen,llama5}.jsonl` and
the gates-off verification `s10_gatesoff_gpt4o.jsonl`.

### Redundancy grid (in the gap between clusters)

Pairwise MiniLM cosine among each user's memory texts (the same model the
redundancy gate uses), from the s9 + s10 episode logs, deduped by memory
id so distinct memories with identical text still form pairs. **Exact
duplicates (cos ≥ 0.99) separated out:** gpt-4o 21 pairs, qwen 12, llama
3 (the verbatim profile re-writes).

The distinct-pair (cos < 0.99) distribution is **bimodal** — a
distinct-memory cluster low and a near-duplicate cluster high, with an
empty valley between:

| model | n (distinct) | distinct cluster | **empty gap** | near-dup cluster |
|-------|-------------|------------------|---------------|------------------|
| gpt-4o | 210 | ≤ 0.367 | **0.367 → 0.636** (width 0.269, empty 0.375–0.60) | ≥ 0.636 |
| qwen2.5:7b | 279 | ≤ 0.30 | ~0.30 → 0.60 (sparse valley, 1–3 pairs/bin) | ≥ 0.60 |
| llama3.1:8b | 111 | (weakly bimodal, small n) | shallow valley ~0.484 → 0.529 | — |

**Proposed redundancy grid placed IN THE GAP** (not at percentiles — a
percentile grid would land ON the clusters):

| model | proposed grid | rationale |
|-------|--------------|-----------|
| gpt-4o | `[0.40, 0.50, 0.60]` | inside the wide empty gap 0.37–0.64 |
| qwen2.5:7b | `[0.35, 0.45, 0.55]` | valley shifted slightly lower |
| llama3.1:8b | `[0.45, 0.55, 0.60]` | shallow valley ~0.48–0.53 |
| shared | `[0.40, 0.50, 0.60, 0.65]` | common gap region across all three |

A drop threshold `T` in the gap means the gate drops genuine near-
duplicates (pairwise ≥ ~0.64) while never cutting into distinct memories
(≤ ~0.37). **Caveat:** these come from an injected-set reconstruction
(the `none`-mode logs carry `redundancy_pairwise = null`), and the MiniLM
redundancy space differs from the retriever's similarity space (the
documented calibration caveat in `memory-providers.md`); sample sizes are
modest (llama smallest).

## Related files

- `aios/memory/learner/usage.py` — `UsageLabeler` + `UsageLabelerRunner`.
- `aios/memory/learner/episodes.py` — `EpisodeLogger.log_usage`.
- `aios/syscall/syscall.py` — post-response `label_async` hook.
- `aios/memory/context_injector.py` — `diagnostics["injected_texts"]`.
- `runtime/launch.py` — builds the runner (shared MiniLM getter).
- `scripts/validate_usage_labeler.py` — builds the negatives-inclusive
  set, judge-bias check, balanced-accuracy sweep, ROC AUC.
- `scripts/episodes.py` — fold tool `used` / `use_ratio` columns.
- `tests/modules/memory/test_usage_labeler.py`,
  `tests/fixtures/usage_labels.jsonl` — tests + balanced-accuracy
  regression fixture (721 rows).

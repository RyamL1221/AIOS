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

## Validation design (held-out, with known negatives)

The original Subtask-9 validation judged only the labeler's own
positives, so 99.1% of the judged pairs were "used" and every agreement
metric was **base-rate-dominated** (F1 stayed 0.96–1.00 across a wide
threshold range and the F1-max landed at a trivial `(0.20, 0.10)` that
predicts "used" almost always). This revision rebuilt the validation set
to include **known negatives**, dropped an invalid negative source, and
moved to a **held-out** protocol so the metrics discriminate and are not
read on the data the thresholds were tuned on:

`scripts/validate_usage_labeler.py` assembles two pair sources from the
data-collection episode logs (joining the `injection`, `response`, and
`usage` events, with `memory_type` from the MemoryFormatter prefix):

- **`positive`** — an injected memory paired with the response of the
  trial it was injected into (the labeler's own scores from the `usage`
  event). Ground truth = the GPT-5.4 judge label.
- **`diff_user`** (different-user control) — for each injected memory,
  one same-`memory_type` memory drawn from a **different user's** pool,
  paired with this response. By construction the response could not have
  used it → **construction label = not-used**.

**Hard negatives were dropped** (this follow-up). A "same-user,
not-injected-this-trial" pair is NOT a valid negative in **gates-off**
data: with the gates off nothing is dropped, so every retrieved candidate
is injected, and the only same-user memories that are "not injected this
trial" are ones **written after the trial** — including the trial's own
`conversation` memory, which the ConversationExtractor writes
post-response. Pairing a response with a memory that did not exist yet is
not a real negative. **Real hard negatives require a gated run** where a
retrieve gate actually drops candidates; that is left for a gated
collection.

Exact-duplicate memory texts are removed within a trial before sampling.
Constructed `diff_user` semantic + lexical scores are recomputed with the
same shared MiniLM the labeler uses.

**Ground truth is split by construction:** for the negatives the
**construction label is authoritative** (see the judge-bias check below —
the judge is unreliable on negatives); for the positives the judge label
is used (and that judge has a measured ~33% false-"used" rate on the
controls, so positive labels are noisy — stated plainly here).

**Held-out protocol:** the 664 pairs are split **70/30 stratified by
(model, memory_type) with a fixed seed** (`--split-seed 20`). Thresholds
`(u_sem, u_lex)` are chosen by **balanced accuracy on the 70% train split
only**; **every reported metric is computed on the held-out 30% test
split** (n = 200).

**Sample: 664 (memory, response) pairs** — 349 `positive`, 315
`diff_user` (**315 known negatives**, above the ≥150 requirement),
stratified across the three models and three memory types.

Fixture: `tests/fixtures/usage_labels.jsonl`, one row per pair —
`{model, memory_type, source, split, memory_text, response_text,
semantic, lexical, construction_label, judge_label}` (`construction_label`
is present on the 315 negatives, `null` on positives; `split` ∈
{train, test}).

## Judge-bias check (why construction labels are authoritative)

The different-user controls were labeled by the judge with the **ORIGINAL
lenient prompt** (the one used in Subtask 9: "…draws on, reflects, or is
shaped by the memory's information — including tone/style preferences,
not only verbatim facts"), not the tightened prompt.

> **The judge labeled 104/315 = 33.0% of the different-user controls as
> "used" — memories the response provably could not have drawn on.**

That is **far above 10%**, so the judge is stated plainly to be
**unreliable as ground truth for negatives** under the lenient prompt: it
confuses topical similarity for use. This is exactly why the negatives'
**construction labels** (not the judge) are used as truth in the sweep,
and why agreement is reported against **both** label sets below.
Note the corollary: the **positive-class labels also come from this
judge**, so the positive labels carry the same ~33% false-"used" noise,
and the positive-class metrics (precision, F1⁺, FNR) inherit it.

## Agreement and chosen thresholds (held-out)

**Chosen on the 70% TRAIN split (max balanced accuracy vs construction
truth): `u_sem = 0.70`, `u_lex = 0.35`** (train balanced accuracy 0.843).
These are the shipped config values in `config.yaml` /
`config.yaml.example`. **Every table below is on the held-out 30% TEST
split (n = 200)** — the thresholds were never tuned on it.

Metrics: **ROC AUC** on the combined score `max(semantic, lexical)` via
the rank statistic (Mann-Whitney U). Positive class = "used". `spec` =
specificity (true-negative rate). **FPR** = false-positive rate =
FP / actual-negatives; **FNR** = false-negative rate = FN /
actual-positives — these are the per-class **noise estimates the learner
should use**. Cohen's κ is reported only where a stratum has **≥10 of
each label**; otherwise marked **insufficient negatives**.

### vs CONSTRUCTION labels (authoritative — negatives by construction)

| stratum | n | pos | neg | ROC AUC | bal. acc | precision | recall | spec | FPR | FNR | κ |
|---------|---|-----|-----|---------|----------|-----------|--------|------|-----|-----|---|
| **overall** | 200 | 103 | 97 | 0.851 | **0.826** | 0.763 | 0.971 | 0.680 | **0.320** | **0.029** | 0.657 |
| gpt-4o | 82 | 41 | 41 | 0.939 | 0.841 | 0.759 | 1.000 | 0.683 | 0.317 | 0.000 | 0.683 |
| qwen2.5:7b | 107 | 52 | 55 | 0.798 | 0.817 | 0.742 | 0.942 | 0.691 | 0.309 | 0.058 | 0.629 |
| llama3.1:8b | 11 | 10 | 1 | 0.500 | 0.500 | 0.909 | 1.000 | 0.000 | 1.000 | 0.000 | **insufficient negatives** |
| profile | 45 | 18 | 27 | 0.795 | 0.880 | 0.773 | 0.944 | 0.815 | 0.185 | 0.056 | 0.732 |
| conversation | 57 | 28 | 29 | 0.895 | 0.861 | 0.794 | 0.964 | 0.759 | 0.241 | 0.036 | 0.720 |
| task_context | 98 | 57 | 41 | 0.908 | 0.760 | 0.747 | 0.982 | 0.537 | **0.463** | 0.018 | 0.553 |

### vs JUDGE labels (reported because judge "used" rate > 10%)

| stratum | n | pos | neg | ROC AUC | bal. acc | precision | recall | spec | FPR | FNR | κ |
|---------|---|-----|-----|---------|----------|-----------|--------|------|-----|-----|---|
| **overall** | 200 | 135 | 65 | 0.790 | 0.746 | 0.840 | 0.815 | 0.677 | 0.323 | 0.185 | 0.484 |
| gpt-4o | 82 | 47 | 35 | 0.894 | 0.875 | 0.852 | 0.979 | 0.771 | 0.229 | 0.021 | 0.770 |
| qwen2.5:7b | 107 | 78 | 29 | 0.697 | 0.639 | 0.818 | 0.692 | 0.586 | 0.414 | 0.308 | 0.246 |
| llama3.1:8b | 11 | 10 | 1 | 0.500 | 0.500 | 0.909 | 1.000 | 0.000 | 1.000 | 0.000 | **insufficient negatives** |
| profile | 45 | 35 | 10 | 0.803 | 0.686 | 0.909 | **0.571** | 0.800 | 0.200 | 0.429 | 0.254 |
| conversation | 57 | 37 | 20 | 0.885 | 0.882 | 0.941 | 0.865 | 0.900 | 0.100 | 0.135 | 0.739 |
| task_context | 98 | 63 | 35 | 0.933 | 0.717 | 0.773 | 0.921 | 0.514 | 0.486 | 0.079 | 0.471 |

On the held-out test split the labeler reaches **balanced accuracy 0.826**
and **κ 0.657** against the construction truth — real discrimination, not
the base-rate artifact of the original F1-max point. The regression test
in `tests/modules/memory/test_usage_labeler.py` pins the measured
held-out balanced accuracy (0.826) within ±0.05 and includes a test
proving an always-"used" labeler **fails** the floor (bal. acc ≈ 0.5).

**Learner noise estimates (per memory_type, construction truth):**
`conversation` FPR 0.24 / FNR 0.04, `profile` FPR 0.19 / FNR 0.06,
`task_context` FPR 0.46 / FNR 0.02. The labeler over-fires most on
`task_context` (high FPR) and almost never misses a genuine use
(low FNR) — i.e. it is a high-recall, lower-precision signal, and the
positive labels themselves are judge-noisy at ~33%.

## Known blind spots

- **`task_context` over-firing (FPR 0.46).** On the held-out test split
  the labeler marks nearly half the by-construction not-used
  `task_context` controls as "used" (bal. acc 0.760, κ 0.553 — the
  weakest type vs construction). Task-context memories share a lot of
  surface vocabulary with the response even when the response does not
  use their specific content, so the semantic/lexical signals false-fire.
  The learner should treat a `task_context` "used" label as the noisiest.
- **Profile / tone-style vs the JUDGE (recall 0.571).** Against the
  judge's own labels, profile recall is the weakest (0.571, κ 0.254):
  a response can obey a style directive ("prefers concise answers") or
  reflect a profile trait without lexical overlap or high sentence
  cosine, so the surface signals miss it. (Against construction truth
  profile actually scores well — bal. acc 0.880 — because its negatives
  are cleanly separable; the gap is specifically on judge-labeled
  positives, the "used-without-surface-overlap" case.)
- **llama3.1:8b has insufficient negatives (1 in the test split).** Its
  synthetic-data-generation instability (below) produced too few judged
  pairs to form a discriminating negative set, so its per-model κ /
  balanced accuracy are **not trustworthy** and are marked accordingly.
  gpt-4o and qwen2.5:7b are the reliable per-model rows.
- **The judge itself is a blind spot on negatives** — 33.0% false "used"
  on different-user controls (above). Because the positive labels also
  come from this judge, the positive-class metrics carry the same noise.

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

### Decision (g) re-search grids — RESOLVED in Subtask 10, REOPENED in Subtask 13

These are the per-gate threshold **search grids** for the next gated
re-search, derived from the distributions above (similarity + novelty
`max_sim`) and the pairwise-redundancy clustering. Each grid brackets the
mass of its gate's distribution and includes a pass-everything anchor
(`0.0` for the keep-if-`sim ≥ T` similarity gate; `1.01` for the admit-if-
`max_sim < T` novelty gate and the drop-if-`cos > T` redundancy gate),
plus points through the useful operating range. These **replace** the
earlier gap-only redundancy proposal.

**Similarity — keep iff `sim ≥ T`** (lower T keeps more):

| model | grid |
|-------|------|
| gpt-4o | {0.0, 0.47, 0.50, 0.53, 0.58} |
| qwen2.5:7b | {0.0, 0.48, 0.51, 0.53, 0.57} |
| llama3.1:8b | {0.0, 0.47, 0.48, 0.50, 0.53} |

**Novelty — admit iff `max_sim < T`** (higher T admits more; `1.01`
admits even exact duplicates):

| model | grid |
|-------|------|
| gpt-4o | {0.88, 0.92, 0.95, 0.99, 1.01} |
| qwen2.5:7b | {0.86, 0.94, 0.96, 0.99, 1.01} |
| llama3.1:8b | {0.78, 0.83, 0.87, 0.99, 1.01} |

**Redundancy — drop iff `cos > T`** (higher T drops less; `1.01` drops
nothing), **all models:** {0.50, 0.80, 0.90, 0.99, 1.01}.

The redundancy grid spans the two clusters rather than sitting only in
the empty gap: `0.50` sits just above the distinct-memory cluster, `0.80`
/ `0.90` walk into the near-duplicate cluster, `0.99` isolates exact
duplicates, and `1.01` is the drop-nothing anchor. **Caveat:** the
distributions come from an injected-set reconstruction (the `none`-mode
logs carry `redundancy_pairwise = null`), and the MiniLM redundancy space
differs from the retriever's similarity space (the documented calibration
caveat in `memory-providers.md`); sample sizes are modest (llama
smallest). The `1.01` and `0.0` anchors are accepted by the config loader
and the tuned-search runner (verified — see `DEV_STATUS.md`).

### Re-measured on pm_v1 with ranked candidates (Subtask 13)

**Decision (g) is reopened.** The grids above were derived on per-run
generated users, storage-order candidates (Known issue 17) and stores
holding duplicate profile/task writes (Known issue 8). They must be
re-derived on ranked candidates and the fixed dataset (dev split)
in Subtask 15 (the re-validation subtask inserted before the batch loop). First distributions on pm_v1 (qwen2.5:7b,
dev split, users `u020_laura_mitchell` + `u026_alexandra_miller`, 6
interactions each; `scripts/gate_signal_report.py`):

**Retrieval similarity** (every candidate on every `retrieval` event):

| source | n | p10 | p25 | p50 | p75 | p90 |
|--------|---|-----|-----|-----|-----|-----|
| old: gpt-4o (`EPISODE_LOG.md`, GATE_TRACE) | 745 | 0.465 | 0.470 | 0.511 | 0.578 | 0.599 |
| old: qwen2.5:7b (same source) | 8 | 0.476 | 0.488 | 0.496 | 0.540 | 0.594 |
| pm_v1 kernel_shared run a (gates off) | 54 | 0.465 | 0.491 | 0.561 | 0.598 | 0.609 |
| pm_v1 kernel_shared run b (gates off) | 54 | 0.465 | 0.491 | 0.566 | 0.585 | 0.600 |
| pm_v1 kernel_shared_tuned (static) | 34 | 0.465 | 0.467 | 0.505 | 0.613 | 0.649 |

**Novelty `max_sim`** (gated `write` events; null in `none` mode, so
only the tuned run has it):

| source | n | p10 | p25 | p50 | p75 | p90 |
|--------|---|-----|-----|-----|-----|-----|
| old: gpt-4o (`EPISODE_LOG.md`) | 322 | 0.747 | 0.828 | 0.929 | 1.000 | 1.000 |
| old: qwen2.5:7b (`EPISODE_LOG.md`) | 12 | 0.052 | 0.527 | 0.656 | 0.961 | 0.973 |
| old: qwen2.5:7b static all-pass, excl. exact dups (above; p30/p70 there) | 11 | 0.509 | — | 0.937 | — | 0.964 |
| pm_v1 tuned, all gated writes | 16 | 0.254 | 0.564 | 0.934 | 0.946 | 0.958 |
| pm_v1 tuned, conversation | 12 | 0.627 | 0.929 | 0.944 | 0.949 | 0.963 |
| pm_v1 tuned, task_context (first write) | 2 | 0.512 | 0.518 | 0.527 | 0.536 | 0.542 |
| pm_v1 tuned, profile (first write) | 2 | 0 | 0 | 0 | 0 | 0 |

What changed:

- **No more saturation at 1.0.** Profile and task_context are written
  once per user and then updated in place (`update` / `noop` are not
  gated), so the gated writes are the two first writes and the
  conversations. The old p75/p90 of 1.0 were exact-duplicate profile
  re-creations.
- **Conversation writes sit at ~0.93–0.96.** At the tuned qwen novelty
  threshold (0.6) 10 of 12 conversation writes were rejected (each
  user keeps only its first conversation).
- **Retrieval similarity still tops out around 0.61–0.65** (best
  candidate per trial 0.51–0.65), the same band as before. The tuned
  qwen similarity threshold (0.9) therefore kept and injected nothing
  in all 12 trials (Known issue 13), versus 2–5 injected per trial with
  gates off.
- Samples are small (2 users × 6). The re-derivation in Subtask 15
  should use more dev users and a static all-pass collection pass for
  `max_sim`.

Episode logs: `logs/episodes/s13_{ks_a,ks_b,tuned}_20261015_161027.jsonl`.

## pm_v1 re-validation and labeler v2 (Subtask 15)

**Why.** In Subtask 14 the labeler marked every injected memory "used"
on pm_v1 (124 / 124, 31 / 31). The Subtask-10 negatives were OTHER
users' memories, which are easy to reject; on pm_v1 a user's memories
all share that user's vocabulary, and the lexical rule always fires.

**Validation set** (`scripts/usage_validation.py pairs`), from the
Subtask-13/14 pm_v1 logs and the three Subtask-15 signal runs (4 users,
qwen2.5:7b / llama3.1:8b / gpt-4o): 2,356 pairs.

* **injected** (737): memories injected into a trial's prompt, labeled
  by a strict GPT-5.4 judge (`judge`): used = the response contains
  content attributable to THIS memory and not to the other injected
  memories or the query (reasons recorded). 125 judged used: conversation
  41 / 576 (most conversation memories repeat each other), profile
  29 / 80, task_context 55 / 81.
* **hard negatives** (899): the same user's stored memories NOT injected
  in that trial (label 0 by construction).
* **easy negatives** (720): other users' memories.

**2b. The old labeler (0.70 semantic / 0.35 lexical) on hard
negatives:** false-positive rate 0.723 on the Subtask-13/14 logs
(conversation 0.981, profile 0.493, task_context 0.380) and 0.92-0.98 on
the Subtask-15 runs (qwen 0.980, llama 0.919, gpt-4o 0.919;
conversation 0.96-1.00). Diagnosis confirmed. It also fails easy
negatives on pm_v1 (0.50 on the older logs).

**2c. v2 features** (`aios/memory/learner/usage.py`):

* `specific_lexical`: the share of the memory's distinctive tokens that
  no other memory of the user (the trial's candidates and the other
  injected memories), the query or the formatter templates contain, and
  that appear in the response;
* `margin` (sentence margin): max over response sentences of (this
  memory's cosine minus the best cosine of any other memory or the
  query); a global margin (best minus best other) was also computed and
  separated less well (pooled AUC vs hard negatives: conversation 0.53).
  The v1 features are kept and logged.

`used = margin >= m OR specific_lexical >= x`, per memory type.

**2d. Judge check by counterfactual** (`counterfactual`, 50 qwen pairs
balanced by judge label and memory type): the qwen answer regenerated at
temperature 0 with and without the memory (the injector's memory block
from the log, minus that memory's entry), and GPT-5.4 asked whether
memory-specific content disappeared. Agreement 34 / 50 (68%): when the
judge said used, the content disappeared in 21 / 24 (88%); when it said
unused, it disappeared in 13 / 26 (50%). The judge's positives are
reliable; it is conservative (some memories it calls unused did change
the answer; part of that is generation variance, since removing any
memory changes a temperature-0 answer). Hard negatives are true by
construction, so the hard-negative results below do not depend on the
judge's negatives; the "judged unused" FPR does, and is likely an
overestimate.

**2e. Thresholds and held-out accuracy** (`evaluate`). With 4 users a
70 / 30 split by user is 3 / 1, and the held-out user (u035) has no
judged-used conversation pair, so the held-out estimate is
**leave-one-user-out** (thresholds fit on three users, scored on the
fourth, pooled); thresholds shipped are fit on all four. Profile and
task-context memories are rendered with the current formatter (readable
labels since Known issue 26 was fixed; the numbers below are after that
fix, the earlier generic-label rendering gave 0.877 / 0.904 / 0.979).

| memory type | rule | thresholds (margin, specific_lexical) | LOO bal. acc. vs hard | FPR hard | FNR | bal. acc. vs easy | FPR judged-unused |
|-------------|------|-----------------|------|------|------|------|------|
| conversation | v2 | 0.175, 0.2 | **0.887** | 0.055 (n 564) | 0.171 (41 pos) | 0.859 | 0.241 (n 535) |
| profile | v2 | 0.375, 0.15 | **0.901** | 0.060 (n 168) | 0.138 (29 pos) | 0.918 | 0.157 (n 51) |
| task_context | v2 | 0.3, 0.3 | **0.979** | 0.024 (n 167) | 0.018 (55 pos) | 0.991 | 0.654 (n 26) |
| conversation | v1 refit (0.8, 0.7) | | 0.742 | 0.369 | 0.146 | 0.922 | 0.400 |
| profile | v1 refit (0.55, 0.55) | | 0.638 | 0.345 | 0.379 | 0.737 | 0.412 |
| task_context | v1 refit (0.8, 0.65) | | 0.937 | 0.036 | 0.091 | 0.955 | 0.731 |

**Two FPRs, two negative sets (reconciliation).** Both come from labeler
v2, pooled leave-one-user-out:

* **FPR on hard negatives** (the BA column): stored memories of the same
  user that were NOT injected, so unused by construction. task_context
  0.024 on 167. This is what the 0.979 balanced accuracy uses.
* **FPR on judged-unused injected memories** (last column): memories
  that WERE injected but the GPT-5.4 judge called unused. task_context
  0.654 on only 26. These negatives are judge labels, and the judge is
  conservative (2d: half of its "unused" calls still changed the answer
  when the memory was removed), so this FPR overstates the labeler's
  error; with 26 negatives it is also imprecise.

The estimator config (`memory.gate_learner.labeler_noise`) uses the
**hard-negative FPR** and the FNR on judged-used positives, per memory
type: conversation 0.055 / 0.171, profile 0.060 / 0.138, task_context
0.024 / 0.018, default (pooled) 0.050 / 0.096. Every type has at least
50 negatives (564 / 168 / 167); the FNRs rest on **fewer than 50
positives** for conversation (41) and profile (29). Caveat: hard
negatives were not in the prompt, so this FPR measures false credit to
absent memories; the rate for injected-but-unused memories lies between
it and the judged-unused figure.

Pooled AUC vs hard negatives (v2 features): conversation margin 0.852 /
specific_lexical 0.886; profile 0.747 / 0.922; task_context 0.916 /
1.000 (before the formatter fix; within 0.01 after). The target
(held-out balanced accuracy >= 0.75 on hard negatives) is met for every
type; no local labeler is needed. Caveats: 4 users; 41 conversation
positives; per-fold conversation accuracy varies by user.

**2f. Shipped.** `usage_labeler.version: v2` with the thresholds above
(config.yaml / config.yaml.example; v1 stays selectable), and the noise
rates above. Regression fixture `tests/fixtures/usage_labels_pm_v1.jsonl`
(features + labels of all 2,356 pairs; 15 with texts for a feature
drift check): the shipped v2 must reach its recorded in-sample accuracy
(0.887 / 0.919 / 0.991) and leave-one-user-out >= 0.75; the old labeler
(0.508 / 0.617 / 0.659) and an always-used labeler (0.5) fail.

**Replay of the Subtask-14 Step-6 logs with v2** (with the Subtask-15
re-judged misses; `usage_validation.py relabel` then
`scripts/fast_loop.py replay`):

* (a) gates off: 36 / 124 injected memories labeled used (v1: 124).
  Corrected usage: conversation 21 / 100 -> 0.20 [0.13, 0.30]; profile
  4 / 12 -> 0.34 [0.13, 0.64]; task_context 11 / 12 -> 0.93 [0.69,
  0.99]. Retrieval bins: conversation 0.00-0.32 in every similarity bin
  0.50-0.64, task_context 0.87-1.00.
* (b) tuned 0.56: 25 / 31 labeled used (all conversations above 0.60;
  with no task context injected they carry its content). Dropped
  task_context: weighted miss rate 0.59 [0.39, 0.76]; dropped
  conversations: 0.00.

The labels now carry signal: with the task context injected,
conversation memories add little specific content (about one in five is
used); the task context is used and its loss is missed.

### Decision (g) grids re-derived on pm_v1 (Subtask 15)

**Runs.** One run per model, pm_v1 dev split, the first 4 users x 12
interactions (u020, u026, u001, u035), local qwen2.5:7b scoring judge,
artifacts `logs/smoke/s15_signals_20261017_200228/`. They use
**permissive static thresholds** (similarity 0.0, novelty 1.01,
redundancy 1.01, no per-model overrides): nothing is dropped or
rejected, so injected content is the same as gates-off, but the kernel
computes and logs the novelty probe and every pairwise cosine, which
`none` mode does not. Every episode invariant and online == replay
passed (gpt-4o's in-run replay check compared against a fast-loop
module loaded before a mid-run code change; a fresh replay is EQUAL).

**Signals** (`scripts/gate_signal_report.py`), p10 / p25 / p50 / p75 /
p90:

| model | signal | pooled | by memory type |
|-------|--------|--------|----------------|
| qwen2.5:7b | retrieval similarity (n=354) | 0.467 / 0.526 / 0.581 / 0.614 / 0.643 | conversation 0.541-0.646; profile 0.460-0.468; task_context 0.493-0.541 |
| qwen2.5:7b | novelty max_sim, non-dup (n=51) | 0.519 / 0.899 / 0.967 / 0.994 / 0.998 | conversation 0.889-0.998; profile 0.0 (first write); task_context 0.511-0.539 |
| qwen2.5:7b | redundancy pairwise (n=1386) | 0.165 / 0.485 / 0.766 / 0.889 / 0.979 | conv/conv 0.751-0.995; conv/task 0.467-0.701; conv/profile 0.035-0.221; profile/task 0.171-0.275 |
| llama3.1:8b | retrieval similarity (n=354) | 0.467 / 0.509 / 0.571 / 0.584 / 0.612 | conversation 0.525-0.617; profile 0.456-0.468; task_context 0.479-0.533 |
| llama3.1:8b | novelty max_sim, non-dup (n=54) | 0.521 / 0.911 / 0.967 / 0.988 / 0.994 | conversation 0.908-0.994 |
| llama3.1:8b | redundancy pairwise (n=1386) | 0.115 / 0.400 / 0.756 / 0.894 / 0.947 | conv/conv 0.720-0.971; conv/task 0.349-0.654; conv/profile 0.058-0.156 |
| gpt-4o | retrieval similarity (n=354) | 0.467 / 0.520 / 0.562 / 0.591 / 0.605 | conversation 0.525-0.605; profile 0.460-0.468; task_context 0.493-0.541 |
| gpt-4o | novelty max_sim, non-dup (n=56) | 0.522 / 0.919 / 0.953 / 0.967 / 0.974 | conversation 0.911-0.976 |
| gpt-4o | redundancy pairwise (n=1386) | 0.117 / 0.465 / 0.771 / 0.863 / 0.907 | conv/conv 0.732-0.917; conv/task 0.432-0.676; conv/profile 0.048-0.139 |

Exact duplicates (max_sim >= 0.999) excluded from novelty: 5 (qwen), 2
(llama), 0 (gpt-4o).

**Grids** by the stated rule (similarity {0.0, p25, p50, p75, p90} of
the pooled candidates; novelty {p50, p75, p90, 0.99, 1.01} of
non-duplicate max_sim; redundancy {p50, p75, p90, 0.99, 1.01} of the
pairwise cosine; values to 3 places, duplicates dropped):

| model | similarity_threshold | novelty_threshold | redundancy_threshold |
|-------|----------------------|-------------------|----------------------|
| qwen2.5:7b | 0.0, 0.526, 0.581, 0.614, 0.643 | 0.967, 0.99, 0.994, 0.998, 1.01 | 0.766, 0.889, 0.979, 0.99, 1.01 |
| llama3.1:8b | 0.0, 0.509, 0.571, 0.584, 0.612 | 0.967, 0.988, 0.99, 0.994, 1.01 | 0.756, 0.894, 0.947, 0.99, 1.01 |
| gpt-4o | 0.0, 0.52, 0.562, 0.591, 0.605 | 0.953, 0.967, 0.974, 0.99, 1.01 | 0.771, 0.863, 0.907, 0.99, 1.01 |

**What the grids imply.** Every non-zero similarity point is above all
profile candidates (0.456-0.468) and most task_context ones
(0.479-0.541) in all three models: with one threshold per model, any
non-zero setting drops the profile on every trial and the task context
on most. The Subtask-15 replay of the re-judged Subtask-14 trials shows
that costs misses (every dropped task_context led to a miss, weighted
rate 0.59 [0.39, 0.76]; dropped conversations to none). Per-memory-type
thresholds are open decision (e). The novelty grid sits at 0.95-1.0
because a conversation write is close to the previous ones (same user,
similar query).

## Related files

- `aios/memory/learner/usage.py` — `UsageLabeler` + `UsageLabelerRunner`.
- `aios/memory/learner/episodes.py` — `EpisodeLogger.log_usage`.
- `aios/syscall/syscall.py` — post-response `label_async` hook.
- `aios/memory/context_injector.py` — `diagnostics["injected_texts"]`.
- `runtime/launch.py` — builds the runner (shared MiniLM getter).
- `scripts/validate_usage_labeler.py` — builds the negatives-inclusive
  set, judge-bias check, 70/30 held-out split, balanced-accuracy sweep on
  train, ROC AUC + FPR/FNR on test.
- `scripts/episodes.py` — fold tool `used` / `use_ratio` columns.
- `tests/modules/memory/test_usage_labeler.py`,
  `tests/fixtures/usage_labels.jsonl` — tests + held-out balanced-accuracy
  regression fixture (664 rows, `split` ∈ {train, test}).

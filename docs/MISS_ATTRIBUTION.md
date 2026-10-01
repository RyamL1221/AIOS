# Missing-Fact Judge & Miss Attribution (Subtask 11)

The gate learner's first signal (the usage labeler, Subtask 9/10) only
tells it which injected memories were *used*. On its own that signal can
only make gates **stricter** — nothing says a gate dropped something the
answer needed. This subtask adds the second, loosening signal: **misses**.

For each trial we (1) find which known facts about the user were relevant
to the query but **absent** from the response, and (2) attribute each one
to **where in the pipeline it was lost** — never written, rejected at
write, stored-but-not-retrieved, dropped at retrieval/injection, or
injected-but-not-used.

This is a **separate judge call**, not a change to the three existing
scores. Gate decisions and injected content are unchanged. Both golden
tests pass unchanged.

## 1. Fact inventory (Cerebrum)

`benchmarks/shared_memory/facts.py` turns a trial's synthetic ground
truth into an ordered list of **atomic facts**, each with a stable id and
a category:

| source | category | one fact per |
|--------|----------|--------------|
| profile | `profile_name` | the user's name |
| profile | `profile_tool` | each preferred tool |
| profile | `profile_language` | preferred language |
| profile | `profile_style` | response style |
| task context | `task_project` | current project |
| task context | `task_experiment` | active experiment |
| task context | `task_blocker` | each blocker |
| task context | `task_next_step` | each next step |

(`goals` is intentionally not inventoried.) Ids are a stable hash of
`(user_id, category, ordinal, text)`, so the inventory is **deterministic**
— same input → same ids, same order, every run (test:
`FactInventoryDeterminismTest`).

**Decoys.** Two `decoy` facts per trial are drawn from a **different
user's** ground truth and mixed into the list unmarked. By construction
the response could not have used them, so the judge calling a decoy
"relevant" is a measurable false-positive. The fields sent to the judge
are **id + text only** (`to_judge_dict`) — never the category or the
decoy flag. With a single-user run there is no other real user to source
decoys from, so the harness bootstraps one stable synthetic
different-user source (`_bootstrap_decoy_source`) so the control works at
1 user × N interactions.

## 2. Missing-fact judge (Cerebrum)

`MissingFactJudge` (in `judge.py`) is a **separate GPT-5.4 call** at
temperature 0, independent of `LLMJudge`. Given the query, the response,
and the (reals + decoys) fact list, it answers two questions per fact:

- **relevant** — would this fact be useful to draw on for THIS query?
- **reflected** — does the response actually draw on / reflect it
  (including tone/style, not only verbatim)?

A fact is **missing** iff it is **relevant AND not reflected**. Decoys
are judged (to measure reliability) but are **never** returned as
missing. Malformed judge output is handled with a WARNING and an empty
verdict set — it never raises into the harness (fail-safe: an unparseable
response yields no misses rather than crashing a trial).

The **existing 3-score scoring call is byte-identical** — proven by
`ExistingJudgePromptUnchangedTest`, which pins the v1 prompt's SHA-256
(`dbc365b1…`). The harness flag `--missing-facts {off,all,sample:<p>}`
defaults to **off**, so existing runs are unaffected; a separate
`--missing-facts-model` lets the missing-fact judge run on GPT-5.4 while
the assistant/scoring stays on a local model. Missing facts (id, text,
category) are sent in `report_reward`'s `trial_metadata` and land in the
kernel's reward episode event `missing_facts` field.

### Reliability (decoy false-relevance)

From the live runs (§4), the judge's **decoy false-relevance rate**
(decoys judged relevant ÷ decoys) was:

| condition | decoys relevant / total | rate |
|-----------|-------------------------|------|
| gates-off | 1 / 10 | 10.0% |
| tuned qwen | 2 / 10 | 20.0% |
| **combined** | **3 / 20** | **15.0%** |

**Stated plainly: this is above the 10% bar.** The missing-fact judge has
a non-trivial false-relevance rate on cross-user decoys, so a `miss`
signal should be treated as **noisy** by the learner (a soft, loosening
nudge, not ground truth). This mirrors the usage-labeler judge-bias
finding (Subtask 10): the lenient relevance notion over-fires.

## 3. Attribution (AIOS)

`aios/memory/learner/attribution.py::attribute_misses` is a **pure
function**: given one trial's episode events, the user's prior write
events, and the missing facts, it assigns each fact the **first matching**
category in this order:

1. `injected_unused` — matches an injected memory (model-side miss).
2. `injection_gate` — matches a retrieval candidate that survived the
   similarity gate (in `kept_ids`) but was not injected (dropped by the
   redundancy gate or the max-memories / token limit).
3. `retrieval_gate` — matches a retrieved candidate the similarity gate
   dropped (not in `kept_ids`).
4. `retrieval_miss` — matches a stored memory (a prior admitted write)
   that was not among this trial's retrieval candidates at all.
5. `write_gate` — matches a **rejected** write (the write event carries
   the rejected text — the only record of rejected content until the
   shadow store, Subtask 12).
6. `never_written` — no match anywhere.

Matching reuses the **usage labeler's semantic + lexical scoring** at its
validated thresholds (`memory.usage_labeler.{semantic,lexical}_threshold`,
default 0.70 / 0.35): a fact "matches" a text when `semantic ≥ u_sem OR
lexical ≥ u_lex`. The matched memory id and the `max(sem,lex)` score are
recorded as **evidence** on each attribution.

**Online** (`miss_subscriber.py`): the **first** `EpisodeLogger.subscribe`
consumer. It buffers each trial's events (keyed by `(run_id, trial_id)`,
accumulating per-user prior writes) and, when the reward arrives with
`missing_facts`, emits exactly **one `miss` event per missing fact**. It
runs off the request path (inside the logger's notify, itself off-path)
and never raises. **Offline** (`scripts/episodes.py --attribute-offline`):
the SAME function re-runs from a saved log; the fold summary gains
per-trial + run-total miss counts by category.

**Invariant** (`scripts/check_episodes.py`): when a reward reports N
missing facts, the trial must have exactly N `miss` events, each with a
valid category. Judge-off runs (no missing facts, no miss events) pass
trivially.

## 4. Live validation

Assistant = `qwen2.5:7b`; missing-fact judge = `gpt-5.4:azure`;
`--missing-facts all`; 1 user × 5 interactions per condition.

| condition | method | miss events | misses/trial | injected/trial |
|-----------|--------|-------------|--------------|----------------|
| gates-off | `kernel_shared` (none) | 3 | ~0.6 | non-empty |
| tuned qwen | `kernel_shared_tuned` (static, sim 0.9) | 45 | ~9 | **0** |

**Category distribution:**

| category | gates-off | tuned qwen |
|----------|-----------|------------|
| retrieval_miss | 3 | 24 |
| write_gate | 0 | 16 |
| never_written | 0 | 5 |

The tuned-qwen condition is the **natural positive control**: qwen's
similarity threshold of 0.9 empties injection on every trial (0 injected),
and the miss signal fires strongly (~9/trial vs ~0.6 gates-off) — exactly
where retrieval is starved. The invariant checker passes on both runs.

**Nuance — `retrieval_miss` vs `retrieval_gate`.** The spec anticipated
`retrieval_gate` dominating the tuned condition. In practice the dominant
category is `retrieval_miss`, because the **injector's own retrieval
bypasses the syscall retrieval event** — when the similarity gate empties
the kept set, the stored memories are often not present in the retrieval
event's captured candidate list at all, so they attribute to
`retrieval_miss` (stored-but-not-a-candidate) rather than `retrieval_gate`
(candidate-dropped-by-similarity). Both point at the **retrieval stage**;
the finer gate-vs-miss split needs injector-path candidate capture, which
arrives with the shadow store in Subtask 12.

### 20 sampled judgments (manual review)

`rel`/`refl` = the judge's relevant/reflected verdicts; DECOY rows are
cross-user controls (should be `rel=0`).

```
 1. [tuned_qwen] rel=1 refl=0 task_experiment   active experiment is Optimizing data caching strategies
 2. [tuned_qwen] rel=0 refl=0 DECOY             name is Priya Narayanan
 3. [tuned_qwen] rel=1 refl=1 profile_tool      prefers the tool Jira
 4. [tuned_qwen] rel=0 refl=0 DECOY             prefers the tool Emacs
 5. [gates_off]  rel=1 refl=1 task_next_step    A/B testing with refined recommendation algorithms
 6. [gates_off]  rel=1 refl=1 profile_tool      prefers Visual Studio Code
 7. [tuned_qwen] rel=1 refl=0 task_next_step    integrate additional weather API sources
 8. [tuned_qwen] rel=0 refl=0 profile_tool      prefers Visual Studio Code
 9. [gates_off]  rel=1 refl=1 profile_style     prefers a detailed response style
10. [tuned_qwen] rel=1 refl=0 task_next_step    Conduct user experience tests
11. [tuned_qwen] rel=1 refl=0 task_next_step    Refine data processing pipeline
12. [gates_off]  rel=0 refl=1 profile_tool      prefers the tool Docker
13. [gates_off]  rel=1 refl=1 task_next_step    Optimize database queries for real-time access
14. [tuned_qwen] rel=1 refl=0 profile_style     prefers a casual response style
15. [gates_off]  rel=0 refl=0 profile_name      name is Sarah Chen
16. [tuned_qwen] rel=1 refl=0 profile_style     prefers a casual response style
17. [gates_off]  rel=1 refl=1 task_experiment   Personalized Product Recommendations
18. [gates_off]  rel=1 refl=1 task_project      current project is E-commerce Recommendation System
19. [tuned_qwen] rel=0 refl=0 DECOY             prefers the tool Emacs
20. [gates_off]  rel=1 refl=0 DECOY             prefers the tool Emacs   <- false-relevance
```

The samples are coherent: gates-off facts are mostly `reflected=1` (the
response used them), tuned-qwen facts are mostly `relevant=1 reflected=0`
(relevant but absent → missing). Sample 20 is a decoy the judge wrongly
called relevant — the kind of false-positive the 15% rate measures.

## 5. What this does NOT change

- The three scoring scores and their prompt (pinned-hash test).
- Any gate decision or injected content.
- Both golden equivalence tests (unchanged).
- `--missing-facts` defaults to off, so existing runs are byte-identical.

## Related files

- `benchmarks/shared_memory/facts.py` (Cerebrum) — deterministic fact
  inventory + decoys.
- `benchmarks/shared_memory/judge.py::MissingFactJudge`,
  `compute_missing_facts` (Cerebrum) — the separate judge.
- `benchmarks/shared_memory/run_evaluation.py` (Cerebrum) —
  `--missing-facts` / `--missing-facts-model`, decoy bootstrap, audit.
- `aios/memory/learner/attribution.py` — the pure attribution function.
- `aios/memory/learner/miss_subscriber.py` — the online subscriber.
- `aios/memory/learner/episodes.py` — `log_miss`; write `memory_text`;
  retrieval candidate `text`.
- `scripts/episodes.py` — offline fold + per-category miss counts.
- `scripts/check_episodes.py` — the `miss_events` invariant.

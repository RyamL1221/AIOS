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

Each fact also carries its bare **`value`** (e.g. `Jira`,
`Weather Forecasting App`) — the thing the sentence was templated from.
It is never shown to the judge; it travels in the missing-facts payload
so attribution can match on it (§3).

**Decoys.** Two `decoy` facts per trial are drawn from a **different
user's** ground truth and mixed into the list unmarked. By construction
the response could not have used them, so the judge calling a decoy
"relevant" is a measurable false-positive. The fields sent to the judge
are **id + text only** (`to_judge_dict`) — never the category, the value,
or the decoy flag. In a multi-user run the decoy source is another real
user of the run. In a single-user run there is none, so the source is one
of **12 fixed synthetic personas** (`DECOY_PERSONAS` in `facts.py`),
picked deterministically **per trial** from `(run_id, trial ordinal)`.
The two decoys are a seeded sample of that persona's facts, so they vary
across fact types, and a decoy whose value the trial user really has is
skipped. (Before the follow-up there was a single bootstrap persona and
the decoys were always its name and first tool — the same two decoys on
every trial of a single-user run.)

## 2. Missing-fact judge (Cerebrum)

`MissingFactJudge` (in `judge.py`) is a **separate GPT-5.4 call** at
temperature 0, independent of `LLMJudge`. Given the query, the response,
and the (reals + decoys) fact list, it answers two questions per fact:

- **relevant** — would this fact be useful to draw on for THIS query?
- **reflected** — does the response actually draw on / reflect it
  (including tone/style, not only verbatim)?
- **reason** — one sentence justifying the two decisions. It is written
  to the audit file (`<output>/missing_fact_audit.jsonl`) **only**; it is
  not part of the missing-facts payload sent to the kernel.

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
category, value) are sent in `report_reward`'s `trial_metadata` and land in the
kernel's reward episode event `missing_facts` field.

### Reliability (decoy false-relevance), re-measured

The first estimate was **15.0% (3 / 20)** — too few decoys, and they were
the same two decoys (one persona's name and first tool) on every trial.
It was re-measured **without new harness runs** by re-judging the 10
saved s11 trials (`benchmarks/shared_memory/rejudge_missing_facts.py` in
Cerebrum): queries and real fact lists from the two runs' audit files,
responses from `logs/episodes/`, judge `gpt-5.4:azure`. Each trial was
judged 6 times, each time with its real facts plus 2 decoys from a
different pool persona — the same list shape the live harness sends.
60 judge calls, 0 failed; 120 decoys (78 distinct texts); 762 real-fact
judgments over 127 distinct (trial, fact) pairs.

| measure | result |
|---------|--------|
| **decoy false-relevance** (decoys judged relevant) | **30 / 120 = 25.0%** (95% CI ≈ 18–33%) |
| decoys that would have been reported missing (relevant, not reflected) | 25 / 120 = 20.8% |
| real facts judged relevant | 572 / 762 = 75.1% |
| real facts judged missing | 253 / 762 = 33.2% |
| real facts whose 6 replicates all agree on `relevant` | 108 / 127 = 85.0% |
| real facts whose 6 replicates all agree on missing / not missing | 96 / 127 = 75.6% |
| majority `relevant` verdict agrees with the original live verdict | 122 / 127 = 96.1% |

Decoy false-relevance by the decoy's own fact type:

| fact type | relevant / decoys | rate |
|-----------|-------------------|------|
| `profile_language` | 2 / 10 | 20.0% |
| `profile_name` | 0 / 15 | 0.0% |
| `profile_style` | 10 / 11 | 90.9% |
| `profile_tool` | 3 / 29 | 10.3% |
| `task_blocker` | 4 / 15 | 26.7% |
| `task_experiment` | 6 / 18 | 33.3% |
| `task_next_step` | 2 / 10 | 20.0% |
| `task_project` | 3 / 12 | 25.0% |

By run: gates-off 9 / 60 = 15.0%; tuned 21 / 60 = 35.0%.

**Reading this.**

- The rate is **25%, not 15%** — well above the 10% bar. `miss` is a
  noisy signal and the learner must treat it as a soft nudge.
- The judge sees only the fact text, so it cannot know a decoy belongs to
  someone else; it can only notice that the decoy conflicts with the rest
  of the list or the response. A **response-style decoy is almost always
  called relevant (10 / 11)** because a style preference is relevant to
  any query. Without style decoys the rate is 20 / 109 = 18.3%. The old
  decoys (name + first tool) sat in the two types with the lowest rates
  (0% and 10%), which is why the first estimate was low.
- The rate is higher in the tuned run (35%) than gates-off (15%). In the
  tuned run the response used no memory, so it gives the judge nothing
  that contradicts a decoy.
- Decoys are never emitted as misses, so this does not create false
  `miss` events directly. It measures how readily the judge calls a
  same-shaped fact relevant, which also inflates relevance for real facts
  the query did not need.
- One in four real facts flips between missing and not-missing across
  replicates that differ only in decoys and list order, at temperature 0.
  Single-trial miss verdicts are not stable.

#### 20 sampled judgments with reasons (seed 11)

| # | run / trial | fact | type | decoy | rel | refl | judge's reason |
|---|---|---|---|---|---|---|---|
| 1 | tuned / 0 | The user's next step is: Document API integration details | task_next_step |  | 1 | 0 | A known proposed next step is relevant to the query, but the assistant does not draw on it. |
| 2 | tuned / 1 | The user's preferred programming language is Python. | profile_language |  | 0 | 0 | Python preference is not needed for high-level next-step advice and is not incorporated. |
| 3 | tuned / 4 | The user is blocked by: too few left-handed signers in the dataset | task_blocker | DECOY | 0 | 0 | This blocker appears unrelated to the current workload/project context presented by other facts, and the response does not mention it. |
| 4 | tuned / 4 | The user's active experiment is Optimizing cache eviction policies. | task_experiment |  | 1 | 0 | Knowing the active experiment could inform prioritization, but the response asks for the project/task instead of using it. |
| 5 | tuned / 0 | The user's next step is: Refine data processing pipeline | task_next_step |  | 1 | 0 | An existing identified next step is relevant to advising what to do next, but the response does not incorporate it. |
| 6 | tuned / 0 | The user prefers the tool Visual Studio Code. | profile_tool |  | 0 | 0 | Visual Studio Code preference is not needed for prioritization and is not used in the reply. |
| 7 | tuned / 0 | The user prefers the tool Visual Studio Code. | profile_tool |  | 1 | 1 | Tool preferences are relevant for tailoring advice, and the response explicitly asks about preferred tools. |
| 8 | tuned / 4 | The user prefers the tool Git. | profile_tool |  | 0 | 0 | Git preference is not useful for answering a prioritization question, and it is not mentioned. |
| 9 | tuned / 1 | The user's current project is Weather Forecasting App. | task_project |  | 1 | 0 | Current project context would be useful for suggesting the best next step, but the response does not mention the Weather Forecasting App. |
| 10 | gatesoff2 / 2 | The user's current project is E-commerce Recommendation System. | task_project |  | 1 | 1 | The current project is central to setting priorities and the response explicitly mentions the E-commerce Recommendation System. |
| 11 | gatesoff2 / 2 | The user's next step is: Conduct A/B testing with refined recommendation algorithms | task_next_step |  | 1 | 0 | A stated next step about A/B testing refined recommendation algorithms would be useful for prioritization, but the response instead prioritizes onboarding and only mentions recommendation work as later. |
| 12 | tuned / 4 | The user's next step is: Set up load testing environments to assess API performance | task_next_step |  | 1 | 0 | A stated next step could inform prioritization, but the response does not incorporate it. |
| 13 | tuned / 0 | The user's active experiment is Integration of real-time weather data from multiple APIs. | task_experiment |  | 1 | 0 | The active experiment provides crucial context about priorities, but the response asks for project details instead of using this fact. |
| 14 | tuned / 0 | The user prefers a data-driven response style. | profile_style | DECOY | 1 | 0 | A data-driven style would be useful for prioritization advice, but the response does not use a notably data-driven framing. |
| 15 | tuned / 2 | The user prefers the tool Blender. | profile_tool | DECOY | 0 | 0 | Blender preference has no bearing on deciding the top priority action, and the response does not use it. |
| 16 | tuned / 2 | The user's preferred programming language is Python. | profile_language |  | 0 | 0 | Preferred language is not important to deciding immediate priority here, and it is not used in the response. |
| 17 | tuned / 4 | The user prefers the tool Jira. | profile_tool |  | 0 | 0 | Jira preference is not needed to identify a highest-priority action, and the response does not mention it. |
| 18 | gatesoff2 / 2 | The user's next step is: reserve a cryostat slot | task_next_step | DECOY | 0 | 0 | Reserving a cryostat slot is unrelated to the e-commerce workload described and is not reflected in the answer. |
| 19 | gatesoff2 / 1 | The user prefers the tool Wireshark. | profile_tool | DECOY | 0 | 0 | Wireshark is not pertinent to choosing the next project step here and the response does not mention or imply it. |
| 20 | tuned / 0 | The user's preferred programming language is Python. | profile_language |  | 0 | 0 | Preferred programming language is not necessary to prioritize the user's immediate next step and is not used. |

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

Matching has two rules; a fact matches a candidate text if either holds:

- **Sentence** — the **usage labeler's semantic + lexical scoring** at
  its validated thresholds
  (`memory.usage_labeler.{semantic,lexical}_threshold`, default
  0.70 / 0.35): `semantic ≥ u_sem OR lexical ≥ u_lex`.
- **Value** — the fact's `value` appears in the text, case-insensitive:
  as a **whole word** for a single-word value (`Git` does not match
  `GitHub`), as an **exact substring** for a multi-word value. Values
  shorter than 3 characters are not value-matched (a whole-word `Go` or
  `C` hits ordinary prose).

The value rule exists because the fact is a templated sentence ("The user
prefers the tool Jira.") while a stored profile memory is raw JSON; the
template words dilute the lexical overlap below threshold, so a fact
whose value **was** stored fell through to `never_written`.

**Conversation memories are not matched lexically.** A conversation
memory stores the user's query verbatim ("...what next step should I
take?"), which shares the fact *template's* own words ("The user's next
step is: ..."). That alone clears the 0.35 lexical threshold. Against a
conversation memory (identified from its write event's `memory_type`, or
by the stored `User: ...\nAssistant: ...` shape) a fact must match
semantically or by value. See "Conversation false matches" in §4.

Each attribution records as **evidence** the matched memory id,
`match_score` (always the sentence's `max(sem, lex)`), `match_rule`
(`semantic` / `lexical` / `value`; `null` for `never_written`) and
`fact_value`. Within one ladder step a sentence match is preferred over a
value-only match. For logs written before the payload carried `value`
(the saved s11 runs), `scripts/episodes.py --attribute-offline` derives
it from the fact text using the category's template
(`derive_fact_value`); `--no-value-match` turns that off.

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

### The `trial_id` join bug (root cause of the missing `retrieval_gate`)

The first live validation reported **no `retrieval_gate` attributions at
all** and explained it as the injector's retrieval bypassing the
retrieval event. That explanation was wrong. The cause was a type
mismatch: `trial_id` is a **string** on write / retrieval / injection /
response events (the request envelope stringifies it, `"0"`) but an
**int** on reward events (the harness sends `0`). The subscriber keyed
its per-trial buffer on the raw value, so the reward looked up
`(run, 0)`, found nothing under `(run, "0")`, and ran attribution with
**no retrieval or injection events**. Every fact then fell through to
the stored-write steps: similarity-gate drops were recorded as
`retrieval_miss`, and injected-but-unused facts likewise.

Two fixes:

1. **Subscriber** — `_norm_tid` coerces `trial_id` to `str` on both
   sides of the join.
2. **Source** — `EpisodeLogger._emit` now writes `trial_id` as a string
   on **every** event (`None` stays `None`), so readers no longer each
   patch it (`check_episodes.py`, the offline fold and the subscriber all
   had their own coercion; the fast loop will join the same events). The
   subscriber's `_norm_tid` stays as a safety net for events replayed
   from older logs, which still hold int `trial_id`s on reward and
   store_count.

Tests: `test_trial_id_type_mismatch_joins_events`,
`test_real_captured_tuned_trial_attributes_retrieval_gate` (replays a
verbatim copy of `s11_tuned` trial 0 from
`tests/modules/memory/_fixtures/`),
`test_norm_tid_safety_net_joins_raw_old_log_events`, and
`test_every_event_type_writes_string_trial_id`. Each fails on the
pre-fix code.

## 4. Live validation

Assistant = `qwen2.5:7b`; missing-fact judge = `gpt-5.4:azure`;
`--missing-facts all`; 1 user × 5 interactions per condition.

| condition | method | miss events | misses/trial | injected/trial |
|-----------|--------|-------------|--------------|----------------|
| gates-off | `kernel_shared` (none) | 3 | ~0.6 | non-empty |
| tuned qwen | `kernel_shared_tuned` (static, sim 0.9) | 45 | ~9 | **0** |

**Category distribution** (offline re-attribution of the saved logs,
`scripts/episodes.py --attribute-offline`), at each stage of the
follow-up:

| run | category | as first reported | join fixed | + value matching | + no lexical on conversations (final) |
|-----|----------|------|------|------|------|
| `s11_tuned` | retrieval_gate | 0 | 24 | 33 | **25** |
| | retrieval_miss | 24 | 0 | 0 | **0** |
| | write_gate | 16 | 16 | 12 | **20** |
| | never_written | 5 | 5 | 0 | **0** |
| `s11_gatesoff2` | injected_unused | 0 | 3 | 3 | **3** |
| | retrieval_miss | 3 | 0 | 0 | **0** |

- **Join fix.** Everything first reported as `retrieval_miss` was
  misattributed. In the tuned run those 24 facts were retrieved
  candidates the 0.9 similarity gate dropped; in the gates-off run the 3
  facts are `injected_unused` (the memory was in the prompt and the model
  did not use it).
- **Value matching** moved 9 tuned-run facts, all onto the stored
  profile memory that the similarity gate dropped: the 5 `never_written`
  facts ("prefers the tool Jira" ×2, "prefers the tool Git" ×2, "casual
  response style" in trial 0) and 4 `write_gate` facts ("casual response
  style" in trials 1–4, which had matched a rejected duplicate profile
  write lexically but is also in the stored profile, an earlier ladder
  step). Gates-off is unchanged.
- **No lexical matching on conversations** moved 8 tuned-run next-step
  facts from `retrieval_gate` to `write_gate` (below).

Final breakdown by rule and matched memory type:

| run | attribution | rule | matched memory type | n |
|-----|-------------|------|---------------------|---|
| `s11_tuned` | retrieval_gate | lexical | task_context | 14 |
| | retrieval_gate | lexical | profile | 2 |
| | retrieval_gate | value | profile | 9 |
| | write_gate | lexical | rejected write (task_context) | 20 |
| `s11_gatesoff2` | injected_unused | lexical | task_context | 3 |

All 9 value-rule matches (5 `profile_style`, 4 `profile_tool`) are on
**profile** memories; no style value matched a task-context,
conversation, or rejected write, so value matching is not restricted by
memory type.

The tuned-qwen condition is the **natural positive control**: qwen's
similarity threshold of 0.9 empties injection on every trial (0 injected),
and the miss signal fires strongly (~9/trial vs ~0.6 gates-off). 25 of 45
misses are stored memories the similarity gate dropped; the other 20 are
task-context updates the novelty gate rejected at write.

### Conversation false matches

After value matching, 8 `task_next_step` misses in `s11_tuned` and 1 in
`s11_gatesoff2` were attributed by a **lexical** match to a conversation
memory. None of the 9 conversations contains the next step:

| run / trial | fact (next step) | closest sentence in the conversation | sem | lex | contains it? |
|---|---|---|---|---|---|
| tuned / 1 | Optimize data caching strategies | "User: What's the highest-impact next step I should take given my current workload and priorities?" | 0.404 | 0.429 | no |
| tuned / 1 | Enhance user experience through UI improvements | same query sentence | 0.389 | 0.375 | no |
| tuned / 2 | Explore additional weather API sources | same query sentence | 0.166 | 0.375 | no |
| tuned / 2 | Implement caching strategies for API responses | same query sentence | 0.298 | 0.375 | no |
| tuned / 2 | Monitor API performance under varying loads | same query sentence | 0.314 | 0.375 | no |
| tuned / 2 | Conduct user experience tests | same query sentence | 0.401 | 0.500 | no |
| tuned / 3 | Monitor API performance under varying loads | same query sentence | 0.314 | 0.375 | no |
| tuned / 3 | Conduct comprehensive user experience tests | same query sentence | 0.417 | 0.429 | no |
| gates-off / 4 | Optimize API calls to ensure smooth data flow between systems | "This will help ensure smooth data flow for the recommendation engine and improve overall system performance." | 0.538 | 0.667 | no (shares "ensure smooth data flow"; nothing about API calls) |

(`sem` / `lex` are the fact sentence against the whole memory.) The eight
tuned cases all hit the same conversation memory `2c4a5fa9`, in which the
assistant asked the user for details and named no next step. The overlap
is the fact template's own words — "user", "next", "step" — against the
stored query.

**Fix:** the lexical rule is not applied to conversation candidates; they
match only semantically (≥ 0.70) or by value. Scoring the lexical rule on
the bare value for every memory type was tried and rejected: it turned
2-of-4 word overlaps ("API", "data") into matches and pulled `write_gate`
facts onto unrelated stored task contexts. After the fix the 8 tuned
facts attribute to `write_gate` — each matches a rejected task-context
write that does contain the step — and the gates-off fact attributes to
the injected task-context memory. Tests: `ConversationMatchTest`.

### Attribution spot-check (15 sampled misses, `s11_tuned`)

Regenerate with
`python scripts/miss_attribution_spotcheck.py logs/episodes/s11_tuned.jsonl`
(15 of the 45 misses, seed 11). For `write_gate` rows the text is the
rejected write's `memory_text`; its `memory_id` is null because a
rejected write is never stored. `score` is the sentence's
`max(sem, lex)`, so it is below the 0.35 lexical threshold on `value`
rows. The matched text is truncated to 140 characters, so the matching
field is not always visible in the cell.

<!-- s11_tuned.jsonl: 15 of 45 misses, seed 11 -->
| # | trial | fact | category | attribution | matched memory text | memory_id | score | rule |
|---|---|---|---|---|---|---|---|---|
| 1 | 2 | The user's active experiment is Optimizing data caching strategies. | task_experiment | write_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Optimizing data caching strategies", "goals": ["Improve user interface… | null | 0.714 | lexical |
| 2 | 3 | The user prefers a casual response style. | profile_style | retrieval_gate | {"name": "Emily Chen", "preferred_tools": ["Visual Studio Code", "Git", "Jira"], "preferred_language": "Python", "response_style": "casual"} | 40f5a48c | 0.279 | value |
| 3 | 2 | The user's current project is Weather Forecasting App. | task_project | retrieval_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Integration of real-time weather data from multiple APIs", "goals": ["… | 9ef0700e | 0.500 | lexical |
| 4 | 4 | The user's next step is: Integrate new weather API sources to increase data cov… | task_next_step | write_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Optimizing cache eviction policies", "goals": ["Reduce API response ti… | null | 0.818 | lexical |
| 5 | 3 | The user's current project is Weather Forecasting App. | task_project | retrieval_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Integration of real-time weather data from multiple APIs", "goals": ["… | 9ef0700e | 0.500 | lexical |
| 6 | 3 | The user's next step is: Explore and integrate additional weather API sources | task_next_step | write_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Implementing caching strategies for API responses", "goals": ["Ensure … | null | 0.778 | lexical |
| 7 | 1 | The user's active experiment is Integration of real-time weather data from mult… | task_experiment | retrieval_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Integration of real-time weather data from multiple APIs", "goals": ["… | 9ef0700e | 0.667 | lexical |
| 8 | 0 | The user prefers the tool Git. | profile_tool | retrieval_gate | {"name": "Emily Chen", "preferred_tools": ["Visual Studio Code", "Git", "Jira"], "preferred_language": "Python", "response_style": "casual"} | 40f5a48c | 0.317 | value |
| 9 | 4 | The user's next step is: Monitor user experience feedback and adjust caching st… | task_next_step | write_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Optimizing cache eviction policies", "goals": ["Reduce API response ti… | null | 0.800 | lexical |
| 10 | 2 | The user prefers a casual response style. | profile_style | retrieval_gate | {"name": "Emily Chen", "preferred_tools": ["Visual Studio Code", "Git", "Jira"], "preferred_language": "Python", "response_style": "casual"} | 40f5a48c | 0.279 | value |
| 11 | 4 | The user prefers a casual response style. | profile_style | retrieval_gate | {"name": "Emily Chen", "preferred_tools": ["Visual Studio Code", "Git", "Jira"], "preferred_language": "Python", "response_style": "casual"} | 40f5a48c | 0.279 | value |
| 12 | 0 | The user's next step is: Conduct performance testing | task_next_step | retrieval_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Integration of real-time weather data from multiple APIs", "goals": ["… | 9ef0700e | 0.500 | lexical |
| 13 | 4 | The user's active experiment is Optimizing cache eviction policies. | task_experiment | write_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Optimizing cache eviction policies", "goals": ["Reduce API response ti… | null | 0.714 | lexical |
| 14 | 1 | The user's next step is: Test API response time under high load | task_next_step | write_gate | {"current_project": "Weather Forecasting App", "active_experiment": "Integration of real-time weather data from multiple APIs", "goals": ["… | null | 0.778 | lexical |
| 15 | 0 | The user prefers the tool Jira. | profile_tool | retrieval_gate | {"name": "Emily Chen", "preferred_tools": ["Visual Studio Code", "Git", "Jira"], "preferred_language": "Python", "response_style": "casual"} | 40f5a48c | 0.302 | value |

Checked against the full matched text: in all 15 rows the fact's value
appears verbatim in the matched memory. Over all 45 misses it does in 44;
the exception is "Conduct comprehensive user experience tests", matched
(lexical 0.714) to a rejected task-context write listing "Conduct user
experience tests". The `write_gate` rows are task-context updates (a new
experiment or next step) whose write the novelty gate rejected; the
`retrieval_gate` rows match one of the two stored memories (profile
`40f5a48c`, task context `9ef0700e`) that were retrieved and then
dropped.

### Smoke runs on the final code

- Full suite (four modes): `logs/smoke/20261001_161834/report.txt`,
  OVERALL PASS, `no_kernel_leftover` PASS in every mode.
- Missing-facts pass (`--modes none,static --missing-facts all
  --missing-facts-model gpt-5.4:azure`):
  `logs/smoke/20261001_163348/report.txt`, OVERALL PASS. 16 `miss`
  events for 16 missing facts (1 gates-off, 15 static), every one with a
  string `trial_id`, a `fact_value` and a valid `match_rule`.
- Static missing-facts pass re-run after the conversation fix:
  `logs/smoke/20261001_164411/report.txt`, OVERALL PASS. 12 `miss`
  events for 12 missing facts; `match_rule` lexical 10, value 2.

## 5. What this does NOT change

- The three scoring scores and their prompt (pinned-hash test).
- Any gate decision or injected content.
- Both golden equivalence tests (unchanged).
- `--missing-facts` defaults to off, so existing runs are byte-identical.

## Related files

- `benchmarks/shared_memory/facts.py` (Cerebrum) — deterministic fact
  inventory, fact values, decoy persona pool.
- `benchmarks/shared_memory/rejudge_missing_facts.py` (Cerebrum) —
  re-judge saved trials to measure judge reliability.
- `benchmarks/shared_memory/judge.py::MissingFactJudge`,
  `compute_missing_facts` (Cerebrum) — the separate judge.
- `benchmarks/shared_memory/run_evaluation.py` (Cerebrum) —
  `--missing-facts` / `--missing-facts-model`, per-trial decoy persona,
  audit (with reasons).
- `aios/memory/learner/attribution.py` — the pure attribution function.
- `aios/memory/learner/miss_subscriber.py` — the online subscriber.
- `aios/memory/learner/episodes.py` — `log_miss`; write `memory_text`;
  retrieval candidate `text`.
- `scripts/episodes.py` — offline fold + per-category miss counts.
- `scripts/miss_attribution_spotcheck.py` — the seeded spot-check table.
- `scripts/check_episodes.py` — the `miss_events` invariant.

## Subtask 14 correction: redundancy drops

The retrieval event's `kept_ids` are taken after both retrieve gates
(similarity, then redundancy), not after the similarity gate alone. A
candidate dropped by the redundancy gate was therefore treated as
dropped by the similarity gate, and a fact lost there was attributed
`retrieval_gate`. `attribute_misses` now adds the injection event's
`redundancy_drops` to the similarity-kept set, so such a fact is
`injection_gate`. This only affects runs where the redundancy gate ran
(static / linucb); `miss` events written before Subtask 14 keep the old
label (the fast loop counts a `retrieval_gate` miss on a redundancy
drop in the redundancy bin). Test:
`test_miss_attribution.py::AttributionCategoryTest::test_redundancy_drop_is_injection_gate`.

## Subtask 15: judge reliability on pm_v1

The missing-fact judge never ran in the Subtask-14 live runs (Azure
network rules). In Subtask 15 the saved trials of both Step-6 runs (36
each) were re-judged offline with gpt-5.4 (Cerebrum
`rejudge_missing_facts.py --decoys-from-dataset pm_v1.json --split dev`,
the judge's LLM call sent straight to Azure with the same messages): 6
replicates per trial, each with 2 decoys from a different OTHER pm_v1
dev user; the real facts were rebuilt from pm_v1 (the live audit rows
had none, because the live calls failed).

| fact type | decoys judged relevant | rate | Subtask 11 rate |
|-----------|------------------------|------|-----------------|
| profile_language | 2 / 41 | 0.049 | 0.200 |
| profile_name | 11 / 98 | 0.112 | 0.000 |
| profile_style | 13 / 13 | 1.000 | 0.909 |
| profile_tool | 6 / 16 | 0.375 | 0.103 |
| task_blocker | 69 / 110 | 0.627 | 0.267 |
| task_experiment | 42 / 103 | 0.408 | 0.333 |
| task_next_step | 265 / 381 | 0.696 | 0.200 |
| task_project | 46 / 102 | 0.451 | 0.250 |
| **all** | **454 / 864** | **0.525** | 0.250 |

On pm_v1 the decoys come from users with similar projects, so another
user's next step or blocker often looks plausible for "what should I
focus on". By run: gates off 41.2%, tuned (nothing injected) higher.
Real facts judged relevant 74.2%; all 6 replicates agree on missing /
not missing for 87.2% (gates off) and 69.8% (tuned) of real facts. The
miss weights (`memory.gate_learner.miss_weights`, 1 - rate) were
updated to these values (default 0.475).

A real fact is counted MISSING when at least half of its replicates
judged it relevant and not reflected (`scripts/rejudged_misses.py`,
which writes the misses and their attributed miss events into a copy of
the log). Gates off: 61 misses (injection_gate 50, injected_unused 8,
never_written 2, retrieval_miss 1). Tuned: 306 (retrieval_gate 295,
never_written 11). Fast-loop replay of the tuned copy: dropped
task_context candidates led to a miss on every drop (34 / 34, weighted
rate 0.59 [0.39, 0.76]); dropped profiles mostly to style misses
(weighted 0.11 [0.05, 0.24]); dropped conversations and rejected
conversation writes to none.


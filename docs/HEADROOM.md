# Headroom on pm_v1 (Subtask 16, Step 2)

How much can memory gating change quality and cost on the pm_v1
benchmark? Measured before the learner pilot, because Subtask 15's tuned
thresholds came out close to gates-off and gpt-4o scored 5.00 out of 5
in its confirmation runs.

## Setup

* pm_v1 dev split, the SAME first 4 users x 12 interactions (48 trials)
  for every condition and model; GPT-5.4 judge (`gpt-5.4:azure`).
* qwen2.5:7b and gpt-4o, one kernel per (model, condition), run
  2026-10-18 14:54-18:12 by `scripts/headroom_runs.py --tag s16`
  (artifacts `logs/headroom/s16/`, episode logs
  `logs/episodes/hr-s16-*.jsonl`, harness results
  `../Cerebrum/results/headroom/s16/`). No failed trial; config restored
  byte-identical after every run.
* Conditions:
  * **A** kernel_shared: gates off.
  * **B** inject profile + task context only: static mode with the new
    per-memory-type thresholds (Step 1): conversation similarity 1.01,
    every other similarity 0.0; novelty and redundancy 1.01 (writes
    unchanged).
  * **C** B plus no conversation writes (conversation novelty 0.0, which
    rejects every conversation write).
  * **D** nothing injected (`memory.auto_inject: false`): the lower
    bound.
* Score = mean of the judge's three scores (profile usage, task usage,
  integration; 1-5). Differences are PAIRED per trial (same user, same
  interaction) against A, with 95% bootstrap intervals (10,000
  resamples). Report: `scripts/headroom_report.py --tag s16`
  (`logs/headroom/s16/report.json`).

## Results

### qwen2.5:7b

| Condition | Mean score | Diff vs A (95% CI) | Trials at 5.0 | Injected block tokens / trial | Injected tokens profile / task / conversation | Written tokens / trial | s / trial (mean, p90) |
|---|---|---|---|---|---|---|---|
| A gates off | 3.639 | — | 2% | 1335 | 12 / 41 / 1230 | 691 | 54, 66 |
| B profile + task only | 4.403 | **+0.764 [+0.556, +0.986]** | 2% | 210 | 36 / 131 / 0 | 586 | 50, 58 |
| C B + no conversation writes | 4.479 | **+0.840 [+0.632, +1.056]** | 10% | 210 | 36 / 131 / 0 | 148 | 44, 52 |
| D nothing injected | 1.097 | −2.542 [−2.743, −2.333] | 0% | 0 | 0 / 0 / 0 | 265 | 26, 29 |

### gpt-4o

| Condition | Mean score | Diff vs A (95% CI) | Trials at 5.0 | Injected block tokens / trial | Injected tokens profile / task / conversation | Written tokens / trial | s / trial (mean, p90) |
|---|---|---|---|---|---|---|---|
| A gates off | 4.104 | — | 15% | 1484 | 9 / 30 / 1399 | 991 | 19, 24 |
| B profile + task only | 4.826 | **+0.722 [+0.562, +0.882]** | 71% | 210 | 36 / 131 / 0 | 702 | 17, 20 |
| C B + no conversation writes | 4.806 | **+0.701 [+0.535, +0.868]** | 69% | 212 | 36 / 133 / 0 | 151 | 17, 20 |
| D nothing injected | 1.028 | −3.076 [−3.222, −2.931] | 0% | 0 | 0 / 0 / 0 | 252 | 12, 15 |

Written tokens split by type (per trial): profile ~4, task context
~141-145, conversation 543 (qwen A) / 847 (gpt-4o A), 0 in C. D still
writes (its conversation writes are short because the responses are).

### Score by interaction index (mean over the 4 users)

| Model | Condition | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| qwen | A | 3.83 | 4.08 | 4.58 | 4.50 | 3.67 | 3.75 | 3.50 | 3.08 | 3.17 | 3.25 | 3.17 | 3.08 |
| qwen | B | 4.50 | 4.33 | 4.33 | 4.42 | 4.42 | 4.33 | 4.50 | 4.33 | 4.58 | 4.33 | 4.33 | 4.42 |
| qwen | C | 4.33 | 4.58 | 4.67 | 4.42 | 4.25 | 4.42 | 4.50 | 4.58 | 4.42 | 4.58 | 4.50 | 4.50 |
| qwen | D | 1.25 | 1.08 | 1.08 | 1.17 | 1.08 | 1.42 | 1.00 | 1.00 | 1.00 | 1.00 | 1.08 | 1.00 |
| gpt-4o | A | 4.83 | 4.67 | 4.67 | 4.33 | 4.08 | 3.83 | 4.08 | 3.83 | 3.67 | 3.83 | 3.75 | 3.67 |
| gpt-4o | B | 4.75 | 5.00 | 4.83 | 5.00 | 4.75 | 5.00 | 4.75 | 4.67 | 4.83 | 4.83 | 5.00 | 4.50 |
| gpt-4o | C | 4.67 | 4.75 | 5.00 | 4.83 | 4.67 | 4.67 | 4.75 | 5.00 | 4.67 | 5.00 | 4.67 | 5.00 |
| gpt-4o | D | 1.00 | 1.00 | 1.08 | 1.00 | 1.00 | 1.00 | 1.08 | 1.00 | 1.00 | 1.08 | 1.00 | 1.08 |

## What this says

**Does injecting conversation memories change quality on pm_v1? Yes:
they lower it.** Leaving them out (B) raises the mean judge score by
+0.76 (qwen) and +0.72 (gpt-4o), both intervals far from 0. Not writing
them at all (C) is no worse than B (C − B: +0.08 qwen, −0.02 gpt-4o).

**Why.** Under A, profile and task-context memories are injected in
only 25-33% of trials (0.33 / 0.25 per trial). The assistant's own
conversation memories are long (~490 tokens each) and are ordered first;
once a user has about four of them, the injector's fixed token budget
(`max_memory_tokens: 2000`) fills with three conversation memories and
the profile and task context no longer fit (e.g. qwen A trial 11: 10
conversation + 1 profile + 1 task candidates, all kept, 3 conversation
memories injected). This is the fixed filter, not a gate (all gates are
off in A). It explains the decline over a session: A starts near B and
falls by about one point by interaction 7, while B and C stay flat.

**How many tokens can be saved without loss?** All of the conversation
injection: B and C inject 210 tokens per trial instead of 1335 (qwen) /
1484 (gpt-4o), **84-86% fewer**, with higher quality. C also writes
**about 78-85% fewer tokens** (148 / 151 vs 691 / 991 per trial) with no
loss against B. Wall-clock per trial falls with them (qwen 54 -> 44 s,
gpt-4o 19 -> 17 s).

**Memory matters**: with nothing injected (D) both models score ~1.

**Ceiling.** gpt-4o under B scores 5.0 in 71% of trials (mean 4.83), so
for gpt-4o little quality headroom is left above B; qwen under B is at
4.40 with 2% at 5.0, so some remains for it.

## Implications for the pilot

* The quality gain on pm_v1 is in WHICH memory types are injected, and
  it is large (~0.7-0.8). A learner that gates per memory type (Step 1)
  can find it: the gain comes from dropping conversation memories, and
  the fast loop's usage labels see that they are rarely used.
* The tuned static baseline (Subtask 15, one similarity threshold per
  model, 0.0) cannot express it; a per-type static configuration (B / C)
  can. B or C is the natural "oracle" condition for the pilot.
* With the guardrail defaults (40 vs 80 trials), a learner needs ~200
  trials per model for its first guarded change (simulator,
  `docs/BATCH_LOOP.md`); a 48-trial run cannot show learning.
* The decline over interactions under A is the token-budget interaction
  above; a session longer than 12 interactions would widen the gap.

## Known limits

* 4 users, one run per condition: the intervals cover trial-to-trial
  noise on these users, not user-to-user variation.
* The judge sees memory use; a condition that injects less may also be
  judged on a shorter, cleaner context.
* Written tokens are the `content_tokens` of admitted writes and
  updates (fixed tokenizer); embedding cost is not counted.

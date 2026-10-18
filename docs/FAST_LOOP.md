# The fast loop (Subtask 14)

The gate learner has three loops. The **fast loop** runs after every
trial: it folds that trial's episode events into statistics in the
learner sidecar (`LearnerStore`, `.aios_state/gate_learner.sqlite`). The
batch loop (Subtask 16) reads them to propose gate settings.

It is **observation only**. With the fast loop on or off, no gate
decision, stored memory, prompt or injected content changes, and it is
off by default (`memory.gate_learner.fast_loop.enabled: false`). Both
golden equivalence tests are unchanged.

Code: `aios/memory/learner/fast_loop.py` (update rule, subscriber,
replay), `aios/memory/learner/store.py` (schema v3),
`aios/memory/learner/estimators.py` (read-time estimates),
`aios/memory/learner/sim.py` (simulator). Tools: `scripts/fast_loop.py`,
`scripts/learner_store.py summarize`, `scripts/check_episodes.py
--fast-loop-sidecar`, `scripts/e2e_smoke.py`.

## 1. Statistics (schema v3)

All counts are raw. Noise correction and miss weighting happen at read
time (section 4). Every row also keeps a **discounted copy** of its
counters (section 3).

| table | key | counters |
|-------|-----|----------|
| `memory_stats` (extended, `fl_*`) | memory_id | `fl_retrievals`, `fl_kept`, `fl_injected`, `fl_used`, `fl_unused` (usage labels), `fl_injected_tokens`, `last_injected_trial` / `last_used_trial` (the user's trial clock), `fl_misses` / `fl_misses_w` (misses matched to the memory, by attribution, raw / weighted), the admit's novelty bin, first-use clock |
| `fact_type_stats` (extended) | llm_core, fact_type (+ a `memory_type` column) | `admits`, `rejects`, `updates`, `noops`, `probation_admits` / `_promotions` / `_expiries`, `write_gate_misses` (+ `_w`: later write_gate misses matched to a shadow row of this type), `injected`, `labeled_used`, `labeled_unused` |
| `gate_bins` (new) | gate, llm_core, memory_type, bin | retrieval (similarity): `kept_used`, `kept_unused`, `kept_not_injected`, `dropped`, `dropped_then_missed` (+ `_w`); novelty (max_sim): `admitted`, `admitted_later_used`, `admitted_never_used`, `rejected`, `rejected_then_missed` (+ `_w`); redundancy (pair cosine of the dropped item to the item it duplicated): `dropped`, `dropped_then_missed` (+ `_w`) |
| `trial_stats` (new) | run_id, trial_id | user / core clock, block tokens, injected count, used / unused labels, misses by attribution and by fact category (raw / weighted), expected misses, reward |

The fact-type key is unchanged from v2: a fact type already names its
memory type (`profile:new`, `task_context:multi`, `conversation`), so
`(llm_core, fact_type)` is `(llm_core, memory_type, fact_type)`.
`labeled_unused` is kept as well as `labeled_used`, because the usage
rate needs both (usage labels can be missing). `trial_stats` has no
discounted copy: it is one row per trial.

Bookkeeping tables: `fl_applied` (one row per applied event key),
`fl_clocks`, `fl_history` / `fl_base` (discount history), `fl_refs`
(shadow id -> novelty bin, llm_core, memory_type, fact_type).

Bins: width `bin_width` (default 0.02) over [0, 1.02), index
`floor(score / width)` clamped to the last bin (0.58 is bin 29, not 28:
the floor has a 1e-9 guard against float error).

**Migration.** A v2 file is upgraded in place on open: new columns via
`ALTER TABLE`, new tables via `CREATE TABLE IF NOT EXISTS`, one
transaction. Tested on two real v2 sidecars from Subtask 13 (the smoke
probation pass, 3 probation memories; Step 6 tuned, 10 shadow rows):
every existing row and column is unchanged and the fast loop runs on
the migrated file (`tests/modules/memory/test_fast_loop.py::
MigrationV2toV3Test`, fixtures `_fixtures/learner_store_v2_*.sqlite`).
The development sidecar is migrated the next time the kernel opens it.

## 2. Update rules

`apply_trial(store, namespace, trial_events, prior_events, config)`
folds one trial's events into the store. `prior_events` (the user's
earlier write events) fill in metadata of memories the store has no row
for.

- **Idempotent and incremental.** Every event is recorded under a
  content key (sha1 of its canonical JSON) in `fl_applied`; an applied
  event is skipped. The first application needs the trial's `reward`
  (it fixes the trial's clocks and creates its `trial_stats` row); any
  later call applies only new events, with the trial's stored clocks.
- **write**: admit / reject / update / noop counts on the fact type;
  admitted and rejected writes with a novelty probe (`max_sim`) count in
  the novelty bin; an admit records its bin on the memory; a reject's
  `shadow_id` is remembered (`fl_refs`).
- **retrieval**: per candidate `fl_retrievals` (+ `fl_kept`); a dropped
  candidate counts `dropped` in its similarity bin. The candidate's bin
  and kept flag are saved in the trial's index for later events.
- **injection**: `fl_injected`, injected tokens, `last_injected_trial`,
  the fact type's `injected`; kept-but-not-injected candidates count
  `kept_not_injected`; each redundancy drop counts `dropped` in the
  redundancy bin of its pair similarity.
- **usage**: `fl_used` / `fl_unused`, the fact type's labels, and
  `kept_used` / `kept_unused` in the memory's similarity bin of this
  trial. A memory's first use credits `admitted_later_used` to the
  novelty bin recorded at its admit (a memory admitted in trial 3 and
  first used in trial 7 credits its trial-3 bin). If an earlier use
  arrives late, the credit moves to the earlier clock.
- **miss**: raw and weighted counts on the trial (by attribution and by
  fact category) and on the matched memory; a `retrieval_gate` miss
  matched to a candidate the trial dropped counts
  `dropped_then_missed` in its similarity bin; an `injection_gate` miss
  matched to a redundancy drop counts in the redundancy bin; a
  `write_gate` miss matched to `shadow:<id>` counts
  `rejected_then_missed` in the reject's novelty bin and
  `write_gate_misses` on its fact type. **Since Subtask 15** a drop
  counts once per trial in `dropped_then_missed` and a reject once
  overall in `rejected_then_missed`, weighted by its most reliable miss
  (a dropped task context carries ~10 facts, and counting misses made
  the per-drop rate exceed 1); a reject's credit goes to the reject's
  own clock so the result does not depend on miss arrival order.
  Per-memory and per-fact-type miss counts stay per miss.
- **tier**: promotions / expiries on the fact type; an expiry of a
  never-used memory credits `admitted_never_used` at its admit bin.
- **finalize_run** (offline only: a run has no end event) credits
  `admitted_never_used` for every memory the run admitted that was never
  labeled used and did not expire. `scripts/fast_loop.py replay
  --finalize` / `finalize`.

**Online driver.** `FastLoopSubscriber` is an episode-logger subscriber,
registered by `runtime/launch.py` after the miss and write-tier
subscribers (so it sees their `miss` / `tier` events) and sharing the
write tiers' store. `on_event` only enqueues; one background worker
applies events, so no caller (some emit on the request path) waits on
SQLite. It buffers each trial's events and applies the trial when its
reward and all `len(missing_facts)` miss events have arrived (online the
misses arrive before the reward, inside the reward's notify; offline
after it; both work). Events that arrive after that (usage, a
conversation write, a tier change) are applied incrementally. A trial
whose misses never come is applied at its user's next reward. Buffers
are bounded (256 pending trials, 4096 applied-trial keys, 100,000
queued events). Never raises.

**Offline.** `scripts/fast_loop.py replay <logs...> --sidecar <path>`
feeds saved logs through the same subscriber in synchronous mode.

## 3. Discounting and exactness

Each row's discounted copy multiplies its counts by `discount_gamma`
(default 0.98) per trial: memory rows per trial of the memory's user,
fact-type and gate-bin rows per trial of the llm_core. A trial gets
both clocks when first applied. The stored value is as of the row's
latest clock; for a rate the common factor cancels, for `n` a reader
can decay it to "now" with the scope clock (`LearnerStore.fl_clock`).

Online, events arrive in a different order than in the log (late usage
labels, misses before the reward). For online statistics to equal a
replay of the log **byte for byte**:

- raw counts are integers and weighted misses are integer micro-units
  (weight x 1e6), so addition order does not matter;
- the discounted copy is recomputed from the row's per-clock history,
  `value(T) = base * g^(T - base_clock) + sum(delta_c * g^(T - c))`, in
  clock order, so the floats depend only on the set of contributions.
  History older than one 64-clock window is folded into the base at
  fixed epoch boundaries (multiples of 64), so when the fold happens
  does not matter either. The one inexact case is a contribution more
  than a window late (it is added into the base directly);
- a moved credit (+1 / -1) leaves no zero history row (found by the
  shuffled-arrival test: a zero row shifted the row's latest clock).

`LearnerStore.fast_loop_snapshot()` is the canonical, timestamp-free
dump used for the equality checks.

## 4. Read-time estimators

`aios/memory/learner/estimators.py`, pure functions over stored counts
(raw or discounted). Every estimate returns the point value, a 90%
credible interval, the uncorrected rate and interval, and `n`.

- **Corrected usage rate** (memory, fact type, retrieval bin): the
  labeler says "used" for a truly used memory with probability 1 - FNR
  and for an unused one with probability FPR, so
  `p = (p_obs - FPR) / (1 - FPR - FNR)`, clipped to [0, 1]. The interval
  is a Beta posterior on `p_obs` (uniform prior) mapped through the same
  correction. With 0 of n (n of n) the interval is one-sided from 0 (to
  1), so it contains the observed rate. FPR / FNR per memory type,
  `memory.gate_learner.labeler_noise`, defaults from the Subtask-10
  held-out validation (`docs/USAGE_LABELER.md`): conversation 0.24 /
  0.04, profile 0.19 / 0.06, task_context 0.46 / 0.02, other 0.32 /
  0.029.
- **Per-bin miss rate**: reliability-weighted misses over the items the
  gate turned away in that bin (dropped / rejected), Beta interval.
- **Novelty later-used rate**: later used over later used + never used.
  Not noise-corrected ("ever labeled used" over several injections
  compounds the labeler's FPR), so it is an upper bound.

`scripts/learner_store.py summarize` prints the top and bottom memories
by corrected usage, the fact-type table, per-gate bin tables (bins with
n >= `--min-n`, default 5) and misses by attribution and fact category,
raw and weighted.

## 5. Miss weights

**Updated in Subtask 15** to the decoy false-relevance measured on pm_v1
(`docs/MISS_ATTRIBUTION.md`, "Subtask 15"): next_step 0.304, blocker
0.373, project 0.549, experiment 0.592, tool 0.625, name 0.888,
language 0.951, style 0.0, default 0.475. The Subtask-14 values below
(generated users, persona decoys) are kept for the record.

Misses are a soft signal (DEV_STATUS known issue 9). Each miss carries a
reliability weight by fact category: 1 - the category's decoy
false-relevance rate (`docs/MISS_ATTRIBUTION.md`, "Decoy
false-relevance by the decoy's own fact type": 120 decoys, 10 re-judged
s11 trials, judge gpt-5.4). `profile_style` is excluded (0.0) by
decision.

| category | decoys judged relevant | weight |
|----------|------------------------|--------|
| profile_name | 0 / 15 | 1.0 |
| profile_tool | 3 / 29 | 0.897 |
| profile_language | 2 / 10 | 0.8 |
| profile_style | 10 / 11 | **0.0** (excluded) |
| task_project | 3 / 12 | 0.75 |
| task_experiment | 6 / 18 | 0.667 |
| task_blocker | 4 / 15 | 0.733 |
| task_next_step | 2 / 10 | 0.8 |
| any other (`default`) | 30 / 120 overall | 0.75 |

The per-category samples are small (10-29 decoys), so these weights are
rough; `profile_name`'s 1.0 rests on 15 decoys. Both the raw count and
the weighted sum are stored, so the weights can be revisited without
re-running.

## 6. Simulator

`aios/memory/learner/sim.py` generates episode-event streams in the
shapes and order of real logs, from a model with known truth: users with
memories of each type, each with a true usefulness `p_i` and a base
similarity to queries; truly useful in a trial with probability
`p_i * shape(s)` (constant, or a step: low below `step_at`, high above);
fixed-threshold similarity / redundancy / novelty gates and an injection
cap; a usage labeler with per-type FPR / FNR; a missing-fact judge with
a flip rate, a false-relevance rate and optional style noise (its own
random stream, so a run with and without it is otherwise identical);
change points. `shuffle_late` delays chosen event types to model online
arrival. Deterministic under its seed; built for reuse in Subtasks 16-19.

## 7. Simulation results

`tests/modules/memory/test_fast_loop_sim.py` (`-s` prints the numbers):

Numbers as of Subtask 14. In Subtask 15 the simulator's default labeler
noise became the pm_v1 rates the estimators assume; the re-run gives
coverage 109 / 120, step crossing in the 0.56-0.58 bin (within one bin),
change-point lag 47 (discounted) vs 244 (raw), and uncorrected bias
+0.032 / +0.033 / +0.313 (conversation / profile / task_context).

| test | result |
|------|--------|
| corrected usage recovers true p (120 memories, ~150 labels each) | 90% interval covers the truth for **109 / 120 = 90.8%** (required >= 85%); mean abs error 0.042. Across 8 seeds the coverage averages 90.3% |
| uncorrected rates are biased | for p ~ U(0, 1) the bias is (FPR - FNR) / 2: conversation **+0.089** (expected +0.100), profile **+0.077** (+0.065), task_context **+0.218** (+0.220); corrected -0.011 / -0.011 / +0.003. Uncorrected intervals cover the truth for only 34 / 120 |
| retrieval bins recover a planted step at 0.55 (low 0.1 / high 0.9) | first bin with corrected rate > 0.5: **0.54-0.56** (the step's bin); observed -> corrected: 0.52: 0.21 -> 0.03, 0.54: 0.57 -> 0.51, 0.56: 0.87 -> 0.91 |
| weighted misses ignore style noise | 238 style misses added: raw bin misses 906 -> 1036, weighted 670.73 -> 670.73 (identical, per bin and per memory) |
| discounted counts track a change point (usefulness 1.0 -> 0.1 at trial 150) | corrected discounted rate < 0.5 after **51** trials on the test seed (expected ~39; over 30 seeds mean 39.3, range 28-51); raw counts after **226** (30-seed mean 186, expected ~188) |
| online == replay | identical snapshots with the subscriber fed in log order, with usage events shuffled up to 40 positions later (3 seeds), with usage and miss events shuffled, and with every event duplicated or the stream fed twice |

## 8. Live results

qwen2.5:7b (assistant and scoring judge), pm_v1 dev split, the same 3
users x 12 interactions, fast loop on, scratch sidecars. Artifacts:
`logs/smoke/s14_step6_20261017_155014/` (`summary.json`, kernel /
harness logs, sidecars, invariant reports).

**The missing-fact judge did not run.** Both runs passed
`--missing-facts all --missing-facts-model gpt-5.4:azure`, but every
call (72 per run) failed with `AzureException APIError - Access denied
due to Virtual Network/Firewall rules` (gpt-4o on the same Azure
resource fails the same way). So the runs have **no miss events**: the
weighted-vs-raw miss tables and every `*_then_missed` column are empty,
and the miss rates printed as `0.00 [0.00, x]` are "no data", not
evidence of no misses. The harness and every other check completed;
`kernel_log_clean` fails only on these Azure errors.

| | (a) kernel_shared, gates off | (b) kernel_shared_tuned, qwen similarity 0.56 / novelty 0.95 (this run only) |
|---|---|---|
| episode invariants incl. `fast_loop` | PASS | PASS |
| online == replay | **identical**, 36 trials, 14 gate bins | **identical**, 36 trials, 34 gate bins |
| store_count cross-check | PASS (14 / 14 / 14) | PASS (5 / 6 / 7) |
| fast-loop time per trial (worker) | median 6.2 ms, max 16.4 ms | median 3.3 ms, max 7.3 ms |
| writes: conversation adm / rej | 36 / 0 | 12 / 24 |
| profile / task_context | 3 new, 33 noop / 3 new, 33 update | same |
| injected / labeled used / unused | 124 / 124 / 0 | 31 / 31 / 0 |

**Retrieval bins, (a) gates off** (kept used / unused / not injected;
nothing is dropped with gates off):

| memory type | bins (similarity) |
|-------------|-------------------|
| conversation | 0.50-0.52: 3/0/5, 0.52-0.54: 6/0/11, 0.54-0.56: 0/0/6, 0.56-0.58: 8/0/9, 0.58-0.60: 10/0/32, 0.60-0.62: 44/0/29, 0.62-0.64: 29/0/1 |
| profile | 0.46-0.48: 11/0/21 |
| task_context | 0.48-0.50: 2/0/5, 0.50-0.52: 3/0/8, 0.52-0.54: 7/0/9 |

**Retrieval bins, (b) tuned 0.56** (from a replay of the run's log with
the redundancy fix below): every profile (32) and task_context (34)
candidate is dropped (they score 0.46-0.54); conversations are dropped
below 0.56 (15) and kept above 0.60 (30 kept and injected, all labeled
used; 28 kept but not injected: 26 redundancy drops and the cap).
**Novelty bins, (b)**: conversation 0.94-0.96: 2 admitted / 4 rejected
(both admits finalized never used); 0.96-0.98: 11 rejected; 0.98-1.00:
9 rejected.

**Found here: redundancy drops counted as similarity drops.** The
injector logs a retrieval event's `kept_ids` after BOTH retrieve gates
(similarity, then redundancy), so the first version of the fast loop
counted the 26 redundancy drops at similarity 0.60-0.66 as similarity
drops (the online sidecar of run (b) holds that version; online ==
replay held for the code that ran). The fast loop now takes
`redundancy_drops` from the injection event as "passed the similarity
gate". The same assumption made `attribute_misses` (Subtask 11)
attribute a fact lost to the redundancy gate to `retrieval_gate`; it
now says `injection_gate`. Both fixes have tests that fail without
them.
**Redundancy bins, (b)**: drops at pair cosine 0.74-0.76 (5), 0.78-0.80
(7), 0.88-0.90 (14).

**Corrected usage rates are all 1.0, and that is not credible.** The
usage labeler marked 124 / 124 injected memories used in (a) and 31 / 31
in (b). The lexical rule (>= 0.35) fires on every one: the minimum
lexical overlap is 0.45 (conversation), 0.44 (profile) and 0.68
(task_context); on pm_v1 a fixed user's responses reuse the same
project vocabulary. Semantic >= 0.70 alone would have labeled 24 of 124.
The Subtask-10 noise rates (FPR 0.19-0.46) were measured on per-run
generated users with different-user controls. On pm_v1 the labeler's
effective FPR is close to 1, so the correction cannot separate useful
from useless memories here (DEV_STATUS known issue 23).

**What the bins suggest, and how thin the evidence is.**

- *Similarity threshold (qwen).* All profile candidates score
  0.46-0.48 and all task_context ones 0.48-0.54. Any threshold above
  ~0.48 drops the profile memory on every trial, and above ~0.54 also
  the task context: (b) at 0.56 injected no profile or task context in
  36 trials. With gates off they were injected 12 times each and
  labeled used every time. A single similarity threshold across memory
  types cannot keep profile / task context and also filter
  conversations (0.50-0.64). That points to per-memory-type thresholds
  (or types exempt from the gate). The evidence is a few dozen labels
  per bin, from a labeler that never says "unused", and no misses. It
  shows where the scores fall, not where usefulness changes.
- *Novelty threshold (qwen).* Conversation writes score max_sim
  0.94-1.00. At 0.95 two of 26 were admitted. This bin structure
  (rejected_then_missed) is what the batch loop (Subtask 16) needs for the write gate,
  and it is empty without the miss judge.
- *Redundancy threshold.* Drops at 0.74-0.90 pair cosine, 26 in total,
  no miss data to say whether any mattered.

**Request latency.** The subscriber's `on_event` only enqueues: 0.7 us
median, 2.8 us p99 over the 324 events of run (a) (measured offline).
The worker applies a trial in 3-16 ms. Assistant request latency on a
1 x 4 gates-off run: fast loop off 25.30 s mean (22.0-28.0), on 25.52 s
(22.6-30.3). The difference is well inside Ollama's sampling noise at
n = 4; the fast loop's own cost per trial is ~0.02% of a trial.

**Replay of the Subtask 13 Step 6 logs** (`scripts/fast_loop.py replay
... --finalize`, scratch sidecar, all three logs): 312 events, 36
trials, 6 memories finalized `admitted_never_used`. The same pattern:
every injected memory labeled used (47 / 47 conversation, 13 / 13
profile, 13 / 13 task_context), profile at 0.46-0.48, task_context
0.48-0.54, conversation 0.56-0.66, novelty rejects at 0.94-0.96.

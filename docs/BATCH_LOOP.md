# Batch loop (Subtask 16)

The learner's second loop. The fast loop (Subtask 14, `docs/FAST_LOOP.md`)
folds every trial into statistics; the batch loop reads those statistics
every `batch_size` trials of an llm_core, proposes ONE new gate setting,
and keeps it only if a quality guardrail holds over the trials that ran
under it. Otherwise it restores the previous settings exactly and holds
that parameter for `cooldown` batches. Subtasks 17-19 add gate-specific
proposers; this subtask built the framework and one generic proposer.

Code: `aios/memory/learner/batch_loop.py` (config, settings, estimates,
proposers, guardrail, the loop), `aios/memory/gating/learner_policy.py`
(`gate_policy.mode: learner`), `aios/memory/learner/sim.py`
(`run_closed_loop`, the closed-loop simulator). Tests:
`tests/modules/memory/test_batch_loop.py`, `test_batch_loop_sim.py`,
`test_e2e_smoke_learner.py`, `test_per_type_thresholds.py`.

## Parameters and settings

A parameter is `(gate, llm_core, memory_type)`:

| Gate | Per | Compares | Looser is |
|---|---|---|---|
| similarity | candidate memory type (profile, task_context, conversation) | keep iff `sim >= T` | lower |
| novelty | the write's memory type | admit iff `max_sim < T` | higher |
| redundancy | model only (memory type `""`) | drop iff pair cosine `> T` | higher |

`1.01` turns novelty and redundancy off; `0.0` turns similarity off.

Initial values are the static tuned thresholds (`memory.static_thresholds`,
resolved as `StaticPolicy` resolves them, including the per-memory-type
override entries added in Step 1). The sidecar keeps only values a batch
changed. Learned values are snapped to the fast loop's bin grid
(`bin_width`, 0.02), so a threshold always lies on a bin edge and a move
drops or restores whole bins.

Per-memory-type static thresholds (Step 1): an override entry may name a
`memory_type`; precedence, most specific first, is task_type +
memory_type, memory_type, task_type, llm_core wildcard, default
(`aios/memory/static_thresholds.py`). The similarity gate then compares
each candidate with the threshold for its type
(`GateDecision.thresholds_by_type`, set only when a type differs, so a
config without `memory_type` entries is byte-for-byte unchanged; both
goldens pass). Retrieval events log `thresholds_by_type`, each
candidate's `memory_type` and, in learner mode, `settings_version`.

## A batch

Every `batch_size` trials of an llm_core (its fast-loop core clock), in
the fast-loop worker right after the fast loop applied the trial (a
fast-loop trial hook; off the request path):

1. **Guardrail** for a pending change, once `guard_window`
   non-exploration trials have run under it: bootstrap the difference
   `mean(post) - mean(reference)` of the judge reward, where `post` is
   the first `guard_window` such trials under the new settings and
   `reference` the last `reference_window` non-exploration trials under
   the last accepted settings (identified by settings content, so a
   rollback's version counts as the same settings, and so do the
   settings an accepted empty-range move replaced: that move drops
   nothing, so trials before it still describe the accepted behavior). Accept iff the lower bound at `guard_level` is
   `>= -epsilon`. On a rollback the parameter's previous value is
   restored exactly (a new version whose settings equal the accepted
   ones) and the parameter is held for `cooldown` batches.
2. **Proposal**, when nothing is pending and at least `reference_window`
   trials have run under the accepted settings: the proposer's list is
   checked by the framework (`check_proposal`): at most `max_step` (one
   grid step) per parameter, direction consistent with the move,
   evidence `n >= min_evidence`, and an interval that supports the move
   (tighten: usage upper bound `<= max_drop_usage`; loosen: weighted miss
   lower bound `> max_drop_miss`), parameter not on cooldown. One
   proposal is applied: loosening first (strongest miss evidence), then
   the largest tightening. One pending change per llm_core.
3. A `batch` episode event with the guardrail result, every proposal
   with the framework's verdict and reason, the applied proposal, and
   the settings after the batch.

A move across a score range in which the gate has never scored anything
(and the gate has seen at least `min_evidence` items of the type) drops
nothing: it is accepted at once without a guardrail window
(`accepted_without_guardrail`). Without this, a threshold at 0.0 with no
candidates below 0.3 could never move: there is no evidence in an empty
range, and a guardrail on a change that changes nothing only adds noise.

## The generic proposer

Per parameter, from the fast-loop gate bins of that llm_core and memory
type (`GateEstimates`; a range pools the bins that lie fully inside it):

* **Loosen** when the bins the parameter currently turns away, one step's
  worth, show a weighted miss rate whose lower bound exceeds
  `max_drop_miss` (similarity / redundancy: `dropped_then_missed_w` over
  `dropped`; novelty: `rejected_then_missed_w` over `rejected`).
* Otherwise **tighten** to the strictest threshold within one step whose
  newly dropped range has a noise-corrected usage upper bound
  `<= max_drop_usage` (similarity: `kept_used` / `kept_unused`; novelty:
  the usage labels of the memories admitted in those bins), or that the
  gate never scored anything in (see above).
* **Redundancy is loosen-only**: the fast loop has no usage evidence by
  pair similarity for pairs that were kept.

Evidence counts. Similarity and redundancy bins use the discounted counts
(`discounted: true`, decayed to the core's clock); a range whose
discounted evidence is below `min_evidence` falls back to its all-time
raw counts (evidence `counts: "raw"`), so a sparse range just above a
threshold cannot stay undecidable for ever (seen in the simulator with
the 40 / 80 guardrail: a threshold stuck at 0.02 below a range holding a
few candidates). **Novelty evidence is always raw**: a novelty bin gets at most one write per trial, so with the
fast loop's `discount_gamma` 0.98 a 0.1-wide range never reaches 20
effective observations (the simulator showed this: discounted n stayed
near 16 while the raw count was 91). Novelty usage comes from memory rows
(per injection) because the fast loop's `admitted_never_used` resolves
only at expiry or the end of a run.

## Exploration

With probability `explore_rate` a trial runs with ONE parameter one step
(`max_step`) looser. The draw is a deterministic hash of
`(seed, run_id, trial_id)`, made at the trial's first gate call and reused
by all its gate calls; the parameter is drawn the same way among those
that can be loosened. A hard cap holds at every trial: explored trials of
an llm_core never exceed `explore_rate` times the trials seen. An
exploring trial emits one `explore` episode event; the batch loop records
it in `bl_trials` (the exploration ledger) and leaves it out of both
guardrail windows. Its statistics feed the fast loop like any other
trial: that is the point (it gives evidence on the bins one step past the
threshold). An explored novelty admit stays in the store.

With the shipped static values (similarity 0.0, novelty 0.99 / 1.01,
redundancy up to 1.01) most parameters are already at their loosest, so
there is little to explore until a batch tightens something.

## Learner mode

`gate_policy.mode: learner` builds `LearnerPolicy`; it fails at startup
unless `gate_learner.fast_loop.enabled` and `gate_learner.batch_loop.
enabled` are both true. `runtime/launch.py` registers the batch loop
(`register_batch_loop`) after the fast loop, on the fast loop's sidecar,
and wires the policy (settings loaded from the sidecar, exploration
counts, the `explore` emitter). `/memory/gating_status` reports
`policy_mode: learner` with the current settings, versions and
exploration share. Like the static policy it records no rewards and has
no total-wipeout fail-open.

## Store (schema v4)

New tables (a v3 file is upgraded in place; tested on a real Subtask-15
smoke sidecar): `bl_settings`, `bl_versions` (full settings per version),
`bl_history` (init / change / accept / rollback entries with proposal id,
evidence, guardrail result), `bl_state` (version, batch index, pending
change, cooldowns, accepted settings), `bl_trials` (reward, settings
version, exploration flag and parameter per trial).
`LearnerStore.batch_loop_snapshot()` is timestamp-free: online equals a
replay of the log through the fast loop with a batch loop attached.

## Config

`memory.gate_learner.batch_loop` (validated at startup;
`BatchLoopConfig.from_config`):

| Key | Default | |
|---|---|---|
| enabled | false | learner mode needs true |
| batch_size | 20 | trials of an llm_core per batch |
| min_evidence | 20 | evidence n a move needs |
| max_step | 0.1 | largest move per batch (also the exploration step) |
| max_drop_usage | 0.1 | tighten only if the dropped range's usage upper bound is at most this |
| max_drop_miss | 0.05 | loosen when the turned-away range's miss lower bound exceeds this |
| guard_window | 40 | trials under a change before the guardrail decides |
| reference_window | 80 | trials under the accepted settings it is compared with (null = guard_window) |
| epsilon | 0.25 | tolerated drop in mean judge reward (non-inferiority margin) |
| guard_level | 0.9 | one-sided level of the bootstrap lower bound |
| cooldown | 3 | batches a rolled-back parameter is held |
| explore_rate | 0.05 | cap on the share of exploring trials |
| bootstrap_samples, seed, discounted, level | 2000, 0, true, 0.9 | |

## Simulation results (Step 4)

`run_closed_loop` drives the real policy, fast loop and batch loop. Truth
is planted per memory type: conversation memories below similarity 0.5
are useless, conversation writes with `max_sim >= 0.9` are duplicates,
profile and task-context memories are always useful; the judge reward is
`3 + 0.5 x min(4, useful injected)` plus Gaussian noise with SD 0.45
(pm_v1's per-trial judge scores have SD 0.37-0.51, measured on the
Subtask-15 search), clipped to [1, 5]. Seeded and deterministic.

* **Convergence** (3 seeds, 800 trials, default config: 40 vs 80,
  epsilon 0.25): conversation
  similarity reaches 0.5 and conversation novelty 0.9 (both within one
  step of the planted optimum), stays there (at most 3 changes that move
  what is dropped after convergence), and drops at most 1% of profile /
  task-context candidates. From a strict start (novelty 0.8) the novelty
  threshold loosens to 0.9 on miss evidence.
* **Harmful proposer**: a proposer that tightens profile similarity into
  the useful range with forged evidence is rolled back every time it
  reaches its guardrail (5 seeds), the rollback restores the previous
  settings exactly, and the parameter is refused for `cooldown` batches.
* **Exploration**: exploring trials stay under the cap at every trial
  (35 of 800 at 0.05) and are left out of every guardrail window
  (recomputed from the ledger).
* **Change point**: when conversation memories become useful from 0.25
  at trial 900, the learner loosens from 0.5 back to within one step of
  0.25.
* **Replay**: a run's events replayed through a fresh store reproduce the
  settings trajectory (`batch_loop_snapshot`) and the fast-loop state.

### Guardrail error rates

False rollbacks: a proposer that only moves a parameter with no effect,
50 seeds x 400 trials, reward SD ~0.5:

| Guardrail (all one-sided level 0.9 unless noted) | False rollback rate | Decisions |
|---|---|---|
| **defaults: 40 vs 80 trials, epsilon 0.25** | **0.114** | 325 |
| 20 vs 20, epsilon 0.15 (the first defaults) | 0.668 | 581 |
| 20 vs 20, epsilon 0.15, level 0.8 | 0.540 | 630 |
| 20 vs 20, epsilon 0.3 | 0.299 | 739 |
| 60 vs 100, epsilon 0.15, level 0.8 | 0.205 | 195 |

Detection of real harm (forged-evidence profile tightening, 50 seeds):

| True loss per trial | Defaults (40 / 80 / 0.25) | 20 / 20 / 0.15 |
|---|---|---|
| 0.45 | 1.000 (200 / 200) | 1.000 (400 / 400) |
| 0.20 | 0.805 (124 / 154) | 0.916 (284 / 310) |

**Why the defaults changed (Subtask 16 review).** The first defaults
(20 vs 20 trials, epsilon 0.15) rolled back two thirds of changes with
no effect: with 20 trials per window and per-trial SD ~0.5 the standard
error of the difference is ~0.15, as large as epsilon, so the
guardrail mostly measured noise. The defaults are now 40 vs 80 trials
with epsilon 0.25 (level 0.9): 11% false rollbacks, every 0.45 loss
caught and 80% of 0.2 losses.

The trade-off:

* **A 0.25-point non-inferiority margin.** A change that costs up to
  ~0.25 of mean judge score (on the 1-5 scale) can be accepted; the
  0.2-loss detection rate drops from 92% to 81%. Small harms are left
  to later evidence (the fast loop keeps counting and a later proposal
  can loosen back).
* **About two batches per evaluated change.** A change waits for 40
  non-exploration trials under it (two batches of 20) before its
  verdict, and the first proposal of an llm_core, and the first after
  each accepted or rolled-back change, waits until 80 trials have run
  under the accepted settings (accepted empty-range moves do not reset
  this). In the simulator convergence still takes the same ~800 trials
  (fewer false rollbacks offset the longer windows), but a pm_v1 run of
  48 trials per model cannot complete a single guardrail decision.

The tests pin both rates (`FalseRollbackTest`): the defaults at or
below 0.15, the first defaults above 0.5.

## Known limits

* The guardrail compares windows that are separated in time: in a
  session benchmark later interactions differ from earlier ones (scores
  move with interaction index on pm_v1, `docs/HEADROOM.md`), so a
  window comparison carries that drift.
* Novelty tightening needs usage labels of admitted memories, so it
  waits until those memories have been injected.
* Redundancy can only loosen.
* An explored novelty admit is stored for good; an explored similarity
  or redundancy value affects one trial.

## Milestone pilot (Step 6): pre-registered design and criteria

Recorded 2026-10-19, BEFORE any pilot run; evaluated exactly as written.

**Design.** gpt-4o only (qwen2.5:7b after review). pm_v1 dev split, all
20 users x 12 interactions (240 trials per pass), the same order in
every condition, GPT-5.4 judge (`gpt-5.4:azure`).

| Condition | What | Passes |
|---|---|---|
| A | kernel_shared (gates off) | 1 |
| T | kernel_shared_tuned (current per-model tuned thresholds) | 1 |
| C | oracle: per-type static, conversation similarity 1.01 (profile and task_context 0.0), conversation novelty rejects all (Headroom condition C) | 1 |
| L | kernel_shared_learner from T's thresholds, default batch-loop config (batch 20, guard 40 vs 80, epsilon 0.25, explore 0.05) | 3 consecutive passes over the same 20 users |

Each pass has its own run id, so fresh memory stores (run-scoped user
ids); the learner's sidecar and settings carry over between the L
passes (the kernel restarts between passes and reloads them).

**Must** (both):
1. L pass 3 is non-inferior to T: paired mean difference L3 - T (per
   trial, same user and interaction), 95% bootstrap interval lower bound
   >= -0.25.
2. L pass 3's mean injected block tokens per trial are below T's.

**Target** (both):
1. L pass 3 is within 0.25 of C: paired mean difference L3 - C, 95%
   bootstrap lower bound >= -0.25.
2. The final learner settings move conversation toward being dropped:
   conversation similarity and/or conversation novelty tightened from
   T's values (similarity raised above T's, or novelty lowered below
   T's).

Bootstrap: 10,000 resamples of the paired per-trial differences, 2.5%
and 97.5% quantiles. Trials missing a score in either condition are left
out of that pair (reported).

## Milestone pilot results: gpt-4o (2026-10-19 / 20)

Run by `scripts/pilot_runs.py --tag s16pilot --model gpt-4o` (artifacts
`logs/pilot/s16pilot/`, report `report.md` / `report.json` there,
episode logs `logs/episodes/pl-s16pilot-gpt-4o-*.jsonl`). All six runs
complete, 240 / 240 scored trials each, no kernel left, config restored.
Interruptions: run T was restarted twice (once when the driver was
replaced by the resume-safe version, once after a laptop sleep hung an
Azure call for an hour: the partial logs are kept as `*.partial-*` and
were never used); the driver stopped once on battery before L2 and was
resumed. The learner sidecar carried into L2 / L3 was rebuilt from the
finished passes' logs and checked equal to the online state.

| Run | Mean score | At 5.0 | Block tokens / trial | Injected tokens profile / task / conversation | Written tokens / trial | s / trial |
|---|---|---|---|---|---|---|
| A gates off | 3.967 | 15% | 1527 | 11 / 36 / 1430 | 902 | 21 |
| T tuned | 4.304 | 29% | 1263 | 24 / 78 / 1111 | 899 | 19 |
| C oracle | 4.703 | 58% | 204 | 36 / 126 / 0 | 141 | 17 |
| L1 | 4.219 | 21% | 1302 | 23 / 71 / 1159 | 899 | 20 |
| L2 | 4.207 | 24% | 1316 | 22 / 72 / 1172 | 887 | 19 |
| L3 | 4.271 | 26% | 1257 | 24 / 79 / 1104 | 893 | 19 |

Paired differences (per trial, 95% bootstrap, n = 240 each): L3 - A
+0.304 [+0.217, +0.392]; **L3 - T -0.033 [-0.117, +0.050]**; **L3 - C
-0.432 [-0.526, -0.337]**; L1 - T -0.085 [-0.161, -0.010]; L2 - T
-0.097 [-0.185, -0.010].

Learning curve (mean score per 20 trials, interaction order):

| Run | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 | 9 | 10 | 11 | 12 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| T | 4.50 | 4.42 | 4.45 | 4.32 | 3.95 | 4.05 | 4.28 | 4.28 | 4.50 | 4.72 | 4.53 | 3.65 |
| L1 | 4.22 | 3.97 | 4.15 | 4.25 | 4.03 | 4.08 | 4.35 | 4.40 | 4.27 | 4.43 | 4.62 | 3.87 |
| L2 | 4.30 | 3.97 | 4.28 | 4.20 | 4.42 | 3.65 | 4.33 | 3.82 | 4.52 | 4.53 | 4.40 | 4.07 |
| L3 | 4.45 | 4.23 | 3.92 | 4.17 | 4.48 | 4.03 | 4.28 | 4.37 | 4.50 | 4.35 | 4.53 | 3.93 |
| C | 4.93 | 4.73 | 4.83 | 4.73 | 4.55 | 4.75 | 4.73 | 4.63 | 4.67 | 4.62 | 4.57 | 4.68 |

**Learner trajectory.** 36 batches over 720 trials. **No guarded change
was proposed, so the guardrail never ran and nothing was rolled back.**
All 30 changes were free moves (ranges the gate had never scored):
similarity for conversation 0.0 -> 0.46, profile 0.0 -> 0.44,
task_context 0.0 -> 0.46 (no retrieved candidate ever scored below
these); novelty for profile 1.01 -> 0.02 and task_context 1.01 -> 0.62
(every first profile write has max_sim 0.0; task_context first writes
0.50-0.60); novelty for conversation 1.01 -> 1.0. Redundancy stayed at
0.771. Exploration: 24 of 720 trials (0.033), mostly redundancy (13)
and similarity for conversation (5) and task_context (4).

**Pre-registered verdicts.**

* Must 1, L3 non-inferior to T (lower bound >= -0.25): **PASS**
  (-0.033 [-0.117, +0.050]).
* Must 2, L3 block tokens below T's: **PASS** as written (1256.9 <
  1263.3), but the difference is 0.5% and within run-to-run variation;
  the learner did not cut tokens in any meaningful sense.
* Target 1, L3 within 0.25 of C: **FAIL** (-0.432 [-0.526, -0.337]).
* Target 2, conversation tightened from T: **PASS** as written
  (similarity 0.0 -> 0.46, novelty 1.01 -> 1.0), but both moves drop
  nothing: no conversation candidate scored below 0.46 and no
  conversation write had max_sim >= 1.0.

**Plain reading.** The learner was safe (L3 matches T) but did not
learn the gain the oracle shows. It made only moves that change
nothing. The reason is the signal, not the guardrail: the generic
proposer drops a range only when the memories in it are rarely used
(usage upper bound <= 0.1), and on gpt-4o conversation memories are
labeled used about 28-48% of the time (noise-corrected, by similarity
range 0.46-0.7). Their harm is displacement: under T the injector's
fixed token budget fills with conversation memories (1111 tokens) and
drops profile and task context (24 / 78 tokens vs 36 / 126 under C).
A per-memory usage rate cannot see that; the missing-fact judge (the
signal that would attribute the lost profile / task facts) was not run
in the pilot. The free-move rule also walked novelty for profile to
0.02 and task_context to 0.62, at the edge of the data: harmless here,
but a later write above those values would be rejected (DEV_STATUS
known issue 30).

## Follow-up: diagnosis and redesign (before the second pilot)

### Why the first pilot learned nothing

1. **Wrong signal.** The generic proposer tightens only where the
   memories it would drop are rarely used (usage upper bound <= 0.1).
   On gpt-4o, conversation memories are labeled used 28-48% of the
   time, so it never proposed dropping them. Their harm is
   displacement: the injector's 2000-token budget (ordered own memories
   first, then trimmed from the tail) fills with ~490-token
   conversation memories and cuts profile and task context (in the
   pilot logs: ~1076 budget / limit cuts per 240 trials under gates-off,
   ~228 under tuned, mostly profile and task context). A per-memory
   usage rate cannot see that.
2. **Free moves took the slots.** One free move per batch used ~600 of
   the 720 trials, including parameters with no traffic (profile and
   task novelty: after the first write those are updates).
3. **No miss signal.** The missing-fact judge was off (harness
   default).

### Attribution of token-budget cuts (Step 4)

A candidate both retrieve gates kept but the budget (or
`max_injected_memories`) cut is attributed `injection_gate`, the same
category as a redundancy drop (`attribute_misses`; `kept_ids` is
recorded in every mode, gates-off included). But the fast loop credited
an `injection_gate` miss only to a redundancy drop, so a budget cut's
miss reached no gate bin. **Fixed:** budget cuts now have their own
`budget` gate bin (`dropped`, and `dropped_then_missed` / `_w` once per
trial, weighted), test `test_budget_attribution.py` (it fails on the
old code). Pilot and smoke learner runs now run the missing-fact judge
on every trial (`scripts/pilot_runs.py --missing-facts all
--missing-facts-model gpt-5.4:azure`; the smoke learner run with the
judge model); sampling is available (`sample:<p>`) but not used.

### Cost-aware proposer (Step 2; `proposer: cost_aware`, the default)

Objective: fewer tokens with quality held; the guardrail is the judge.
Per parameter with traffic in the evidence window (`min_traffic`, 1.0
discounted items):

* **Loosen** when the turned-away range one step past the threshold
  shows a weighted miss rate whose lower bound exceeds
  `max_drop_miss` (unchanged rule). A loosening adds tokens, so under
  cost-aware it is accepted only if the guardrail's lower bound is
  >= 0 (a quality gain), not merely >= -epsilon. Without this the
  learner oscillated: conversation memories dropped by a tightening
  are still useful 40% of the time, are missed, and the non-inferior
  loosening put them straight back.
* **Tighten** when the move drops memories that are currently injected
  (it saves tokens): similarity, one step into the injected data of the
  type (an empty stretch below the data is crossed, it drops nothing);
  novelty, one step below the threshold over the memories admitted
  there. No low-usage requirement. Estimated tokens saved per trial =
  injected items in the range per trial x the type's mean injected
  tokens; ranked by that x (1 - corrected usage) x (1 - weighted miss
  rate of the type's budget cuts in the range); at least
  `min_token_saving` (20) tokens per trial, so a guardrail window is
  not spent on a change too small to matter.
* **Redundancy** stays loosen-only.
* Cooldowns hold a parameter in ONE direction and double on repeated
  rollbacks of the same move (a rolled-back loosening no longer blocks
  the next tightening). Each guardrail records the estimated and the
  realized token change (block tokens, post minus reference window).
* `proposer: generic` keeps the first pilot's rule for the ablation.

### Free moves and traffic (Step 3)

* All pending free moves are applied in one batch, accepted at once,
  and do not take the batch's slot (the real proposal of the same batch
  is still made); the settings they replace stay in the reference
  window.
* Free moves exist only on the similarity gate and stop one step
  (`max_step`) below the lowest score the gate has seen for the type
  (both proposers): known issue 30 (novelty walked to 0.02 / 0.62 in the
  first pilot) cannot recur.
* No proposal for a parameter without traffic in the evidence window.

### Simulation (Step 5)

The closed-loop simulator now has a token budget (`token_budget`: the
ranked kept list is trimmed from the tail until it fits, as the
injector does), per-type value (`gain_by_type`), user-major sessions
(`user_major`: each user's 12 interactions in a row, as the harness
replays pm_v1) and injected texts sized to their tokens. Planted
**pm_v1 pattern** (`test_batch_loop_budget_sim.py`): conversation
memories used 40% of the time but worth 0.15, numerous (one per
interaction), similar (0.5-0.7) and long (490 tokens); profile and task
context worth 0.8, used 90% / 80%, short (60 / 130) and less similar
(0.3-0.45); 2000-token budget; reward SD 0.45; 80 users x 12 = 960
trials. The oracle drops conversation memories (similarity 1.01 for
conversation): its effective value is 0.8, "within one step" is >= 0.7.

20 seeds, last 240 trials:

| | Reached oracle (within one step) | Trials to reach (median, range) | Reward L - T | Reward L - C | Tokens / trial L (T, C) | Guarded decisions / rollbacks per run |
|---|---|---|---|---|---|---|
| cost-aware | **20 / 20** | **460** [460, 860] | +0.665 (min +0.558) | -0.035 | 284 (1614, 190) | 8.5 / 4.7 |
| generic (first pilot's) | 0 / 20 | — | 0.000 | -0.700 | 1614 | 0 / 0 (7.5 free moves) |

Estimated vs realized token change per guarded decision (cost-aware,
96 decisions): mean -366 vs -308 tokens per trial, correlation 0.94.

**pm_v2-like** (conversation memories needed: used 80%, worth 0.5;
profile / task worth 0.1), 20 seeds: the final conversation similarity
stays at 0.30-0.56 (median 0.52): it drops only low-ranked conversation
memories that rarely fit the budget; no tightening of conversation past
0.6 is ever accepted (every deeper step rolled back, differences -0.29
to -0.48). Reward L - T -0.121 (min -0.283) over the last 240 trials,
tokens 1456 vs 1614; 9.6 guarded decisions, 7.1 rollbacks per run (the
rolled-back probes and their 40-trial windows are the cost of
checking).

**False rollbacks** (no-effect changes, 50 seeds): non-inferiority on
tightenings 0.135 (363 decisions) under cost-aware, 0.114 (325) for the
first-pilot rule: unchanged within noise. A no-effect loosening under
cost-aware is rejected by design (0.745 rollback rate on a
loosen / tighten toggle, 102 decisions): it adds tokens and buys
nothing.

**Deviation to approve:** "acceptance stays the guardrail
(non-inferiority, 40 vs 80, eps 0.25)" holds for tightenings; for
cost-aware loosenings the guardrail requires a gain (lower bound >= 0),
for the oscillation reason above.

**Pilot sizing.** In the simulator the first arrival at the oracle
(staying there) is at 460 trials in 12 of 20 seeds, 520-580 in 5,
720 / 800 / 860 in one each: 18 of 20 seeds within 720 trials (three
pm_v1 passes), all 20 within 860.

### Acceptance rules, precisely (approved 2026-10-20)

For a pending change the guardrail takes `post` = the first
`guard_window` (40) non-exploration trials run under the new settings
and computes, for each comparison window `W`, the bootstrap
distribution of `mean(post) - mean(W)` (`bootstrap_samples` = 2000
resamples of each window independently, seeded by the proposal id) and
its **lower bound** = the `1 - guard_level` = 10% quantile, i.e. a
**one-sided 90% lower bound**.

1. **Reference** `W` = the last `reference_window` (80)
   non-exploration trials under the last accepted settings (settings
   replaced by free moves count as the same).
   * A tightening (and any change under `proposer: generic`) passes iff
     lower bound >= `-epsilon` (-0.25): non-inferiority.
   * A cost-aware **loosening "shows a gain"** iff the one-sided 90%
     lower bound of `mean(post) - mean(reference)` is **>= 0** (the
     same bootstrap, same level; recorded as `require_gain: true`).
2. **Cumulative anchor** (`anchor: true`, the default;
   `anchor_update: fixed`, `anchor_epsilon: 0.35`, chosen by the study
   below): `W` = a FIXED window, every non-exploration trial run under
   the starting settings (settings replaced by free moves before the
   first guarded change count as the same), the last 160 at most,
   collected until the first guarded change is applied and then
   frozen. It never moves. Every change, of either direction, must
   also pass lower bound >= `-anchor_epsilon` (-0.35) against it (same
   bootstrap, same one-sided 90% level). The moving variants are kept
   for the ablation: `best_mean` (the anchor becomes an accepted
   change's post window when its mean exceeds the anchor's mean) and
   `significant` (only when the one-sided 90% lower bound of
   `mean(post) - mean(anchor)` is > 0); `anchor_epsilon: null` uses
   `epsilon`.

A change is accepted only if every check it is subject to passes;
otherwise it is rolled back (previous settings restored exactly; the
parameter held in that direction for `cooldown` x 2^(k-1) batches after
its k-th consecutive rollback). The guardrail result records
`reference_accept`, the anchor comparison (`anchor`: window size, means,
difference, lower bound, margin, accept, the proposal it came from;
`null` for the fixed anchor), and the estimated vs realized token
change.

### Anchor study (2026-10-20)

Closed-loop simulator, cost-aware proposer, guardrail defaults (40 vs
80 trials, epsilon 0.25, one-sided 90%). Conditions to adopt a variant
(set before the study): pm_v1 reaches the oracle (conversation dropped
and staying dropped) in >= 18 of 20 seeds within 720 trials; pm_v2's
worst seed vs tuned no worse than -0.283 (the no-anchor value); false
rollbacks <= 0.20. L - T is the learner's mean reward over the last
240 trials minus the tuned static settings' (20 seeds). The ratchet
pattern (pm_v1 without a token budget, every type useful, conversation
similarity scored 0.3-0.7) is the case the anchor exists for: each
conversation tightening costs a little, and without an anchor those
small accepted losses add up. False rollbacks: a neutral tighten-only
proposer on a no-effect parameter, 50 seeds x 150 rounds (the number
of guardrail decisions in parentheses).

| Variant | pm_v1 reached (<= 720) | pm_v2 L - T mean / worst | Ratchet L - T mean / worst | Anchor-only rollbacks (pm_v2 / ratchet) | False rollbacks | Meets all three |
|---|---|---|---|---|---|---|
| No anchor | 20 (18) | -0.121 / -0.283 | -0.311 / -0.731 | 0 / 0 | 0.135 (363) | yes (no ratchet protection) |
| best_mean, margin 0.25 | 19 (18) | -0.089 / -0.203 | -0.065 / -0.200 | 15 / 77 | 0.359 (393) | no (false rollbacks) |
| significant, margin 0.25 | 19 (18) | -0.114 / -0.313 | -0.070 / -0.154 | 6 / 58 | 0.252 (377) | no (false rollbacks, pm_v2) |
| fixed, margin 0.25 | 20 (18) | -0.111 / -0.313 | -0.127 / -0.287 | 2 / 38 | 0.166 (368) | no (pm_v2 worst) |
| **fixed, margin 0.35** | 20 (18) | -0.121 / -0.283 | -0.210 / -0.456 | 0 / 27 | 0.135 (363) | **yes: the default** |

All variants reach the oracle at a median of 460 trials (range
460-860). The moving anchors protect best against the ratchet but
raise false rollbacks: a moving anchor's window is the best-looking
post window so far, so noise biases it upward and a no-effect change
is then compared with a lucky window. The fixed anchor has no such
selection; with margin 0.25 it still costs one pm_v2 seed (-0.313), at
0.35 it never fires on pm_v1 / pm_v2 noise or no-effect changes (same
pm_v2 and false-rollback numbers as no anchor) and still stops 27
ratchet steps, cutting the ratchet's mean loss from -0.311 to -0.210
and its worst seed from -0.731 to -0.456. The cumulative loss it
allows is bounded by about 0.35 against the starting settings (at the
one-sided 90% bound), not by 0.25 per step.

## Second pilot results: gpt-4o (2026-10-20)

Learner variant: cost-aware proposer, free moves batched, miss judge on
every trial, **cumulative anchor `fixed` with margin 0.35** (chosen by
the anchor study above). Same pre-registered design and criteria as the
first pilot (pm_v1 dev, 20 users x 12 interactions, three passes L1-L3
from T, GPT-5.4 judge); A, T and C are the first pilot's runs
(`--baseline-tag s16pilot`). Tag `s16pilot2`; report in
`logs/pilot/s16pilot2/report_gpt-4o.md`. Every pass exited cleanly
(one restart of L1 from trial 0 after a planned stop at 38 trials; no
stall, no retry, no kernel left).

| Run | Mean score | At 5.0 | Block tokens | Injected P / T / C |
|---|---|---|---|---|
| A | 3.967 | 15% | 1527 | 11 / 36 / 1430 |
| T | 4.304 | 29% | 1263 | 24 / 78 / 1111 |
| C | 4.703 | 58% | 204 | 36 / 126 / 0 |
| L1 | 4.307 | 25% | 1143 | 24 / 78 / 992 |
| L2 | 4.594 | 40% | 435 | 36 / 126 / 227 |
| L3 | 4.299 | 41% | 194 | 27 / 126 / 0 |

Paired (95% bootstrap, n = 240): L3 - T -0.006 [-0.135, +0.124];
L3 - C -0.404 [-0.510, -0.299]; L3 - A +0.332; L2 - T +0.290
[+0.197, +0.383]; L1 - T +0.003.

**Pre-registered verdicts.** Must 1 (L3 non-inferior to T) PASS;
Must 2 (fewer block tokens than T: 194 vs 1263) PASS; Target 1 (L3
within 0.25 of C) **FAIL**; Target 2 (conversation tightened:
similarity 0.0 -> 0.68, novelty 1.01 -> 0.62) PASS. Must: pass;
Target: fail.

**Decisions.** 7 guarded decisions and 3 free moves (all three at
clock 20, similarity 0.0 -> the edge of the data: conversation 0.4,
profile 0.34, task context 0.38); exploration 32 / 720 trials (0.044).

| Clock | Change | Outcome | Diff vs ref (lower bound) | Anchor lower bound (bar -0.35) | Est. / realized tokens per trial |
|---|---|---|---|---|---|
| 100 | novelty conversation 1.01 -> 0.92 | accepted | +0.083 (-0.054) | -0.060 | -456 / -60 |
| 200 | novelty conversation 0.92 -> 0.82 | accepted | +0.088 (-0.033) | +0.044 | -437 / -277 |
| 300 | novelty conversation 0.82 -> 0.72 | accepted | +0.263 (+0.171) | +0.369 | -380 / -517 |
| 400 | similarity conversation 0.4 -> 0.58 | accepted | -0.179 (-0.250) | +0.139 | -240 / -54 |
| 500 | similarity conversation 0.58 -> 0.68 | accepted | +0.071 (-0.008) | +0.372 | -396 / -106 |
| 600 | similarity profile 0.34 -> 0.54 | **rolled back** | -1.650 (-1.721) | -1.299 | -36 / -40 |
| 660 | novelty conversation 0.72 -> 0.62 | accepted | -0.125 (-0.217) | +0.218 | -54 / -2 |

The anchor never decided an outcome (every accepted change also passed
it; the rolled-back one failed both checks). Estimated token savings
overstate the realized ones in 5 of 7 decisions (the estimate counts
injected tokens of the dropped range; the budget then refills part of
the freed space with other memories).

The verdicts above are the pre-registered ones and stand as recorded
(Must: PASS; Target: FAIL). The comparisons below that exclude the
profile window or keep only L3's last 60 trials are **post-hoc
analyses**, chosen after seeing the results; they explain the failure
and do not change any verdict. The next pilot (`s16pilot3`) uses the
same pre-registered criteria, unchanged.

**Why Target 1 failed.** The clock-600 profile tightening (0.34 ->
0.54, an estimated 36 tokens per trial) dropped the profile memory
from 100% of trials to 1.7% and cost -1.6 points while it ran (L3
trials 120-179; learning-curve blocks 7-9 at 2.98 / 3.10 / 3.22). The
guardrail rolled it back at its first decision, but the 60 trials
under it (40-trial window plus the batch wait) account for the whole
L3 - C gap. Post-hoc: outside that window L3 - C = -0.013 [-0.083, +0.059]
(n = 180) and L3 - T = +0.411 [+0.300, +0.522]; post-hoc, over L3's
last 60 trials (final settings) L3 - C = +0.017 [-0.122, +0.167]. The learner
found settings as good as the per-type oracle C with fewer tokens than
C (194 vs 204) (post-hoc reading); the cost is the exploration of one harmful change.
The cost-aware proposer has no usage requirement for a tightening
(the guardrail judges quality), so it will try a small-saving
tightening of a memory type that is used on every trial; DEV_STATUS
known issue 34.

## Follow-up 2: removal guard and early stop (known issue 34)

The second pilot's only harmful change was a cost-aware tightening of
an always-used, essential type (profile similarity 0.34 -> 0.54: an
estimated 36 tokens per trial; it removed the profile from 98% of
trials and cost -1.65 for 60 trials, 25% of L3). Two mechanisms, both
on by default after the study below.

**(a) Removal guard** (`removal_guard: cost_benefit`). The cost-aware
proposer records, for each tightening, `removal_share` (similarity:
the type's injected items in the dropped range / its injected items at
or above the current threshold; novelty: injected tokens of the
memories admitted in the range / of all admitted memories of the type)
and `type_usage_hi` (the type's noise-corrected usage upper bound at
`level`). When `removal_share > removal_share` (0.5), the framework
refuses the move unless its estimated saving is at least
`removal_min_saving` (150) tokens per trial OR `type_usage_hi <=
max_drop_usage` (0.1). `usage_only` requires the usage bound alone
(it would refuse the conversation tightenings that worked: conversation
memories are used 28-48% of the time); `off` does not check. The share
is item-level; for one-memory types (profile, task context) it equals
the share of trials that lose the type.

**(b) Early stop** (`early_stop_trials: 10`, `early_stop_margin: 1.0`).
Once a pending change has 10 non-exploration trials, the guardrail runs
once against the same reference window with margin 1.0 (no gain
requirement, no anchor). If the one-sided 90% lower bound of
mean(post) - mean(reference) is below -1.0, the change is rolled back at
once (status `rolled_back_early`, `guardrail.early: true`, same
restore and cooldown as a normal rollback); otherwise it runs to its
normal 40-trial decision.

**Study** (closed-loop simulator, 20 seeds; false rollbacks 50 seeds x
150 rounds, tighten-only neutral proposer, early rollbacks counted).
Conditions to adopt (set before the study): (1) pm_v1 reaches the
oracle in >= 18/20 seeds within 720 trials; (2) pm_v2 worst seed vs
tuned no worse than -0.283; (3) false rollbacks <= 0.20; (4) the
always-used pattern (`always_used` in `test_batch_loop_budget_sim.py`:
profile and task context used on 90-97% of trials, 90 / 130 tokens,
removing the profile costs ~1.0, scores in a narrow 0.44-0.50 band one
step crosses, as gpt-4o's did): every harmful (rolled-back) tightening
of a type runs <= 20 non-exploration trials and at most one per type,
in >= 19/20 seeds; (5) the ratchet pattern no worse than the current
default (-0.210 / -0.456).

| Variant | pm_v1 reached (<= 720) | pm_v2 L - T mean / worst | Ratchet L - T mean / worst | Always-used seeds ok (harmful changes, max exposure) | False rollbacks | Meets all five |
|---|---|---|---|---|---|---|
| Current default (no guard) | 20 (18) | -0.121 / -0.283 | -0.210 / -0.456 | 0 / 20 (80, 59) | 0.135 (363) | no (4) |
| (a) usage_only | 0 (0) | -0.090 / -0.203 | -0.127 / -0.321 | 19 / 20 (1, 40) | 0.135 (363) | no (1) |
| (a) cost_benefit, 150 tokens | 20 (18) | -0.111 / -0.261 | -0.130 / -0.356 | 19 / 20 (1, 40) | 0.135 (363) | yes |
| (b) early stop 10 / 1.0 | 20 (19) | -0.123 / -0.283 | -0.210 / -0.456 | 0 / 20 (116, 59) | 0.135 (363) | no (4) |
| **(a) cost_benefit + (b)** | 20 (19) | -0.095 / -0.238 | -0.130 / -0.356 | 19 / 20 (1, 40) | 0.135 (363) | **yes: the default** |

Over the whole always-used run the learner's mean reward vs tuned is
-0.359 (worst seed -0.428) under the current default and -0.001 (worst
-0.014) with the removal guard. Medians to the pm_v1 oracle: 460 trials
for every variant (range 440-860).

Reading:
- The usage-only guard refuses the conversation tightenings the pm_v1
  oracle needs (524 refusals over 20 seeds; never reached), as
  expected: conversation memories are used, but they displace more
  valuable ones. The cost-benefit form lets the large ones through and
  still records 201 refusals of smaller conversation moves (proposals
  over 20 seeds, counted per batch) without losing the
  oracle.
- Early stop alone does not fix the trap: it shortens the profile
  removals (about -1.0) to 10 trials, but the task-context removals
  cost about -0.5, under its margin, and every type is retried after
  its cooldown (116 harmful changes). It adds a little on pm_v1 /
  pm_v2 (19 seeds within 720; pm_v2 worst -0.238 vs -0.261) as a
  safety net for severe harms the removal guard cannot see.
- The guard also helps the ratchet pattern (-0.130 vs -0.210): it
  refuses the small conversation steps that ratchet quality down.
- The one always-used seed that fails has one harmful change of 40
  trials (a move under the 0.5 share); no variant fixes it.
- No variant changes false rollbacks: the neutral proposer's moves
  carry no removal share and never trip the 1.0 margin.

**Known limitation: a harmful move just under `removal_share`.** The
removal guard looks only at tightenings that drop more than
`removal_share` (0.5) of a type's injected items. A move that drops
less (in the study, one always-used seed's single harmful change, 40
trials before rollback) is not checked, and if its harm is below the
early-stop margin (1.0) it runs the full guardrail window. Repeated
sub-threshold steps on the same type could add up the same way; the
fixed anchor (margin 0.35) bounds the cumulative loss but not each
window's. Not fixed by any variant studied; a candidate is to scale
the required saving by the share removed (no hard 0.5 cut).

**Second pilot, for reference (pre-registered verdicts as recorded).**
Must: PASS (L3 - T -0.006 [-0.135, +0.124]; block tokens 194 vs T
1263). Target: FAIL (L3 - C -0.404). 60 of L3's 240 trials (25%; 57
non-exploration, 3 exploring) ran under the harmful profile setting.
The next pilot (`s16pilot3`) uses the same pre-registered criteria,
unchanged.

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

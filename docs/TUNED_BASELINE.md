# Tuned static baseline on pm_v1 (Subtask 15)

The `kernel_shared_tuned` baseline: one static threshold per gate per
model (`memory.static_thresholds` per-model overrides), found by a
coordinate search on the fixed dataset. Per-memory-type thresholds are
open decision (e), for the final subtask.

## Grids and rule

The grids are the decision (g) grids re-derived on pm_v1 (Subtask 15,
Step 4; tables and signal percentiles in `docs/USAGE_LABELER.md`), from
permissive-static runs of each model (4 users x 12): similarity {0.0,
p25, p50, p75, p90} of the pooled retrieval candidates; novelty {p50,
p75, p90, 0.99, 1.01} of non-duplicate `max_sim`; redundancy {p50, p75,
p90, 0.99, 1.01} of the pairwise cosine.

| model | similarity | novelty | redundancy |
|-------|------------|---------|------------|
| qwen2.5:7b | 0.0, 0.526, 0.581, 0.614, 0.643 | 0.967, 0.99, 0.994, 0.998, 1.01 | 0.766, 0.889, 0.979, 0.99, 1.01 |
| llama3.1:8b | 0.0, 0.509, 0.571, 0.584, 0.612 | 0.967, 0.988, 0.99, 0.994, 1.01 | 0.756, 0.894, 0.947, 0.99, 1.01 |
| gpt-4o | 0.0, 0.52, 0.562, 0.591, 0.605 | 0.953, 0.967, 0.974, 0.99, 1.01 | 0.771, 0.863, 0.907, 0.99, 1.01 |

## Search

Cerebrum `benchmarks/shared_memory/threshold_search.py` (session mode
added in Subtask 15) driven by `_s15_search_driver.py`, one model per
invocation, search run `s15-search` (progress and per-model reports in
`benchmarks/shared_memory/threshold_search_progress/s15-search/`,
gitignored).

* **Order**: novelty, then similarity, then redundancy; each step holds
  the earlier winners. A gate not yet searched is held at its
  permissive value (similarity 0.0, novelty 1.01, redundancy 1.01): the
  old fixed 0.7 would drop every pm_v1 candidate.
* **Trials**: every candidate replays the same pm_v1 dev users (u020,
  u026, u001, u035) x interactions 1-6 = 24 trials, fresh store per
  candidate (run-scoped user ids), kernel restarted per candidate.
  Assistant = the model under search; judge = GPT-5.4 (`gpt-5.4:azure`).
* **Selection rule (unchanged)**: highest batch mean judge score (each
  trial's reward = mean of its three judge scores); ties go to the
  earliest grid value.
* **Paired comparison**: trial i of every candidate is the same (user,
  interaction), so each candidate's per-trial difference from the
  winner is paired; 95% percentile bootstrap (10,000 resamples, seed
  15). A winner is flagged NOT distinguishable when a grid neighbor's
  interval contains 0.
* **Run times**: qwen 00:00-04:07, gpt-4o 04:07-06:09, llama
  06:10-10:03 (2026-10-18). 0 failed trials. On AC throughout; config
  restored to its baseline after each model; scratch collections dropped.

## Results

Winners: **similarity 0.0 for every model**; novelty qwen 0.99, gpt-4o
1.01, llama 0.967; redundancy qwen 0.889, gpt-4o 0.771, llama 1.01.


### qwen2.5:7b — novelty_threshold: winner 0.99 (mean 4.278; NOT distinguishable from [0.967, 0.994])

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.967 | 4.264 | 24/0 | -0.014 [-0.153, +0.125] (n 24) | 1231 |
| 0.99 | 4.278 | 24/0 | winner | 1187 |
| 0.994 | 4.222 | 24/0 | -0.056 [-0.264, +0.111] (n 24) | 1171 |
| 0.998 | 4.250 | 24/0 | -0.028 [-0.194, +0.125] (n 24) | 1183 |
| 1.01 | 4.250 | 24/0 | -0.028 [-0.181, +0.097] (n 24) | 1186 |

### qwen2.5:7b — similarity_threshold: winner 0.0 (mean 4.181; distinguishable)

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.0 | 4.181 | 24/0 | winner | 1179 |
| 0.526 | 2.333 | 24/0 | -1.847 [-2.236, -1.458] (n 24) | 779 |
| 0.581 | 1.264 | 24/0 | -2.917 [-3.111, -2.708] (n 24) | 528 |
| 0.614 | 1.097 | 24/0 | -3.083 [-3.278, -2.847] (n 24) | 225 |
| 0.643 | 1.097 | 24/0 | -3.083 [-3.278, -2.875] (n 24) | 27 |

### qwen2.5:7b — redundancy_threshold: winner 0.889 (mean 4.333; NOT distinguishable from [0.766, 0.979])

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.766 | 4.278 | 24/0 | -0.056 [-0.222, +0.125] (n 24) | 831 |
| 0.889 | 4.333 | 24/0 | winner | 1139 |
| 0.979 | 4.264 | 24/0 | -0.069 [-0.250, +0.097] (n 24) | 1218 |
| 0.99 | 4.236 | 24/0 | -0.097 [-0.264, +0.056] (n 24) | 1201 |
| 1.01 | 4.139 | 24/0 | -0.194 [-0.431, +0.014] (n 24) | 1220 |

### gpt-4o — novelty_threshold: winner 1.01 (mean 4.403; distinguishable)

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.953 | 4.333 | 24/0 | -0.069 [-0.250, +0.111] (n 24) | 1214 |
| 0.967 | 4.389 | 24/0 | -0.014 [-0.139, +0.097] (n 24) | 1279 |
| 0.974 | 4.194 | 24/0 | -0.208 [-0.333, -0.083] (n 24) | 1217 |
| 0.99 | 4.208 | 24/0 | -0.194 [-0.361, -0.042] (n 24) | 1278 |
| 1.01 | 4.403 | 24/0 | winner | 1272 |

### gpt-4o — similarity_threshold: winner 0.0 (mean 4.236; distinguishable)

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.0 | 4.236 | 24/0 | winner | 1294 |
| 0.52 | 2.556 | 24/0 | -1.681 [-2.097, -1.278] (n 24) | 1031 |
| 0.562 | 1.222 | 24/0 | -3.014 [-3.278, -2.764] (n 24) | 481 |
| 0.591 | 1.181 | 24/0 | -3.056 [-3.278, -2.819] (n 24) | 471 |
| 0.605 | 1.014 | 24/0 | -3.222 [-3.431, -3.028] (n 24) | 401 |

### gpt-4o — redundancy_threshold: winner 0.771 (mean 4.653; distinguishable)

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.771 | 4.653 | 24/0 | winner | 1152 |
| 0.863 | 4.458 | 24/0 | -0.194 [-0.389, -0.000] (n 24) | 1200 |
| 0.907 | 4.500 | 24/0 | -0.153 [-0.319, +0.014] (n 24) | 1306 |
| 0.99 | 4.333 | 24/0 | -0.319 [-0.528, -0.111] (n 24) | 1335 |
| 1.01 | 4.347 | 24/0 | -0.306 [-0.514, -0.097] (n 24) | 1341 |

### llama3.1:8b — novelty_threshold: winner 0.967 (mean 4.208; NOT distinguishable from [0.988])

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.967 | 4.208 | 24/0 | winner | 989 |
| 0.988 | 4.153 | 24/0 | -0.056 [-0.278, +0.153] (n 24) | 1031 |
| 0.99 | 3.875 | 24/0 | -0.333 [-0.681, +0.000] (n 24) | 1167 |
| 0.994 | 3.944 | 24/0 | -0.264 [-0.514, -0.028] (n 24) | 1104 |
| 1.01 | 4.125 | 24/0 | -0.083 [-0.333, +0.153] (n 24) | 1124 |

### llama3.1:8b — similarity_threshold: winner 0.0 (mean 4.194; distinguishable)

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.0 | 4.194 | 24/0 | winner | 826 |
| 0.509 | 2.153 | 24/0 | -2.042 [-2.306, -1.778] (n 24) | 716 |
| 0.571 | 1.125 | 24/0 | -3.069 [-3.222, -2.917] (n 24) | 310 |
| 0.584 | 1.181 | 24/0 | -3.014 [-3.222, -2.806] (n 24) | 275 |
| 0.612 | 1.194 | 24/0 | -3.000 [-3.222, -2.750] (n 24) | 225 |

### llama3.1:8b — redundancy_threshold: winner 1.01 (mean 4.125; distinguishable)

| value | mean score | trials ok/failed | paired diff vs winner [95% CI] | mean block tokens |
|---|---|---|---|---|
| 0.756 | 3.986 | 24/0 | -0.139 [-0.375, +0.111] (n 24) | 718 |
| 0.894 | 3.806 | 24/0 | -0.319 [-0.681, +0.056] (n 24) | 720 |
| 0.947 | 4.042 | 24/0 | -0.083 [-0.389, +0.208] (n 24) | 1087 |
| 0.99 | 3.736 | 24/0 | -0.389 [-0.722, -0.083] (n 24) | 946 |
| 1.01 | 4.125 | 24/0 | winner | 962 |

## What the search shows

* **Similarity: 0.0, decisively, for all three models.** Every non-zero
  grid point loses 1.7-3.2 judge points (all intervals far from 0).
  Under a single per-model threshold, any value above ~0.5 drops the
  profile (scores 0.46-0.47) and most task contexts (0.48-0.54) on
  every trial, and the Subtask-15 miss replay showed dropped task
  contexts are missed. The old qwen tuned value (0.9) is in the
  collapsed region; the Subtask-13 "tuned qwen injects nothing" result
  is explained.
* **Novelty: effectively off.** All grid values sit at 0.95-1.01, where
  nearly every conversation write is admitted. Differences are within
  noise for qwen and llama (winner not distinguishable from its
  neighbors); for gpt-4o the winner 1.01 (gate off) is flagged
  distinguishable only because its single neighbor 0.99 is lower; 0.953
  and 0.967 are within noise of it.
* **Redundancy: small, model-dependent.** gpt-4o gains from filtering
  near-duplicate conversations (0.771 vs no filtering: about +0.31,
  intervals exclude 0; ~190 fewer injected tokens); the step to its
  neighbor 0.863 is borderline (upper bound -0.000). For qwen and llama
  the winners are not distinguishable from neighboring values.
* **Thin evidence.** 24 trials of 4 users per candidate; judge noise is
  about +-0.2 on the mean. Only the similarity result would survive a
  stricter test. The coordinate search also fixes novelty before
  similarity, so interactions between gates are not explored.

## Config

`aios/config/config.yaml` and `config.yaml.example`,
`memory.static_thresholds.*.overrides` (defaults 0.7 unchanged: the
fallback for unlisted models; `static_thresholds.enabled` stays false;
the smoke suite and the harness turn it on for `kernel_shared_tuned`).

## Confirmation runs

One `kernel_shared_tuned` run per model with the winners in config,
pm_v1 dev, 2 users x 6, fast loop on, local qwen judge (artifacts
`logs/smoke/s15_confirm_20261018_100426/`):

| model | mean reward | trials with injection | mean injected memories | mean block tokens | thresholds logged (similarity, redundancy) |
|-------|-------------|-----------------------|------------------------|-------------------|--------------------------------------------|
| qwen2.5:7b | 4.83 | 12 / 12 | 3.2 | 1334 | 0.0, 0.889 |
| gpt-4o | 5.00 | 12 / 12 | 3.0 | 1033 | 0.0, 0.771 |
| llama3.1:8b | 4.61 | 12 / 12 | 4.0 | 1017 | 0.0, 1.01 |

Memories are injected in every trial for every model (the Subtask-13
tuned qwen run injected none). Every episode invariant passed, online
fast-loop statistics equal a replay of each log, store counts match.
llama's novelty gate (0.967) rejected 5 of 12 conversation writes; its
kernel log has one Ollama connection error (DEV_STATUS known issue 6).
The rewards use the local qwen judge, so they are not comparable with
the GPT-5.4 search scores.

## Known limits

* The `default` of each threshold (0.7) is the fallback for a model
  without an override; for similarity it would drop every pm_v1
  candidate. Only the three searched models are covered.
* One threshold per gate per model: the profile / task-context vs
  conversation split that per-type thresholds would allow is open
  decision (e).

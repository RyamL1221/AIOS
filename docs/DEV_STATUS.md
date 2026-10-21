# Self-Improving Memory — Development Status

Branch: `feature/self-improving-memory`. Each subtask lands as commits in
the repos it touches (AIOS kernel and/or the Cerebrum harness) and is
marked with an annotated git tag `subtask-NN` on its final commit.

This document is the single source of truth for where every subtask
stands, the open decisions, the known issues, and the standing rules.

## Standing rules

1. **Run the smoke suite at the end of every subtask** — the end-to-end
   gate-mode suite (`python scripts/e2e_smoke.py`), NOT the unit tests.
   See "Smoke suite" below. **Both unit suites must also be green** at
   the end of every subtask (Subtask 14):
   `.venv/bin/python -m pytest tests/modules/memory/ tests/modules/syscall/ tests/modules/llm/test_ollama_context_window.py tests/environment/ -q`
   (AIOS) and `../Cerebrum/.venv/bin/python -m pytest tests/agents -q`
   (Cerebrum; never while a kernel listens on port 8000 — the
   live-kernel guard in `../Cerebrum/tests/conftest.py` blocks kernel
   traffic from unmarked tests anyway).
2. **Every fix or feature includes a test that fails without it.**
3. **Update this file** (`docs/DEV_STATUS.md`) as part of the subtask.
4. **Tag each subtask** with an annotated `subtask-NN` tag on its final
   commit (do not push tags unless asked).
5. **Dev split for everything except the final evaluation.** All
   development, pilots and tuning replay the benchmark dataset's `dev`
   split (`run_evaluation.py --dataset ... --split dev`); the `test`
   split is used only for the final evaluation (Subtask 23). See
   `docs/BENCHMARK_DATASET.md`.
6. **Never edit `aios/config/config.yaml` while a run is in progress**
   (a smoke run, a live run, a search). Run drivers restore the copy
   they saved at their start, overwriting any edit made meanwhile (lost
   once in Subtask 15).

## Smoke suite

`scripts/e2e_smoke.py` is "the smoke suite". It runs every gate mode
(`none`, `static`, `linucb`, `native`) end to end against the real
kernel + harness and runs the episode invariant checker
(`scripts/check_episodes.py`) plus a direct store-count cross-check and a
kernel-log error scan for each. Config is backed up and restored
byte-identical in a `finally` block (even on failure); artifacts land
under `logs/smoke/<timestamp>/`.

```bash
# full run (all four modes, qwen2.5:7b assistant+judge)
python scripts/e2e_smoke.py

# a subset of modes / a different model
python scripts/e2e_smoke.py --modes none,static --model gpt-4o:azure

# validate only the configs each mode would write (no kernel, no harness)
python scripts/e2e_smoke.py --dry-run
```

The invariant checker is also standalone / importable:

```bash
python scripts/check_episodes.py logs/episodes/<run_id>.jsonl --mode static
```

Every run replays the fixed benchmark dataset (Subtask 13):
`--dataset` defaults to `../Cerebrum/benchmarks/shared_memory/
datasets/pm_v1.json` and `--split` to `dev`; `--no-dataset` restores
per-run generated users. Kernel modes (`none`, `static`, `linucb`) also
run the `upsert_single_memory` check: at most one profile and one
task_context memory per user, and every later write of that type is an
`update` or a `noop`.

`--probation-pass` (Subtask 12) adds a fifth run: static mode with
`memory.write_tiers.probation_band=0.4`, 4 interactions, and a
`probation_accounting` check. Every mode also runs a `shadow_store`
check against a scratch learner sidecar under the artifacts directory.

Latest baseline report: `logs/smoke/20261020_025853/report.txt` —
**OVERALL: PASS** (Subtask 16: all five modes incl. `learner`, plus
the probation pass). Earlier: `logs/smoke/20261018_105022/report.txt` —
**OVERALL: PASS** (Subtask 15, pm_v1 dev, fast loop on, re-searched
static thresholds; all four modes plus the probation pass, which pins
its own novelty threshold of 0.6). Subtask 14:
`logs/smoke/20261017_165252/report.txt` — **OVERALL: PASS** (every
check green, incl. `fast_loop_replay_equal` and the checker's
`fast_loop`). Previous
(Subtask 13): `logs/smoke/20261015_155640/report.txt`, every check green, incl. `upsert_single_memory`,
`write_tiers`, `shadow_store`, `probation_accounting`, the
`store_count` cross-check `logged==direct` and `no_kernel_leftover`). (`logs/` is gitignored, so the report lives
only in the working tree; re-generate with `python scripts/e2e_smoke.py`.)

Every run also turns the fast loop on (Subtask 14; `--no-fast-loop`
leaves it): the checker's `fast_loop` check and `fast_loop_replay_equal`
require the kernel's online statistics to equal an offline replay of the
run's log.

The kernel runs in its own process group; teardown SIGTERMs the group,
waits up to 10 seconds, SIGKILLs it, and `no_kernel_leftover` verifies
no kernel process from the run remains.

25. **`tests/modules/syscall` was failing (fixed in Subtask 15, AIOS
    `a94a649`).** Its stub injector predated the `run_id` argument
    (Subtask 8). The directory is outside the standing unit-suite
    command, so it went unnoticed.
26. **Profiles were injected as generic `key: value` text — RESOLVED
    (Subtask 15, AIOS `d2c46b9`, Cerebrum `a84eefe`).** The formatter
    resolves the schema keys through the SDK's KEY_ALIASES (moved to
    `cerebrum.memory.schema`); task contexts' project / experiment too.
    Original note: The
    ProfileAgent writes `user_name` / `preferred_tools` / ...; the
    MemoryFormatter's profile template expects `name` / `tools` / ..., so
    it falls back to `user_name: ... preferred_tools: ...`. Pre-existing,
    harmless to the labeler (template tokens are excluded); not changed.
27. **Search runner was single-interaction — RESOLVED (Subtask 15,
    Cerebrum `9926ab7`).** `threshold_search.py` now has session mode on
    the fixed dataset, per-model grids, permissive held baselines,
    per-trial persistence and paired comparisons.
28. **Static-threshold defaults are stale.** Each gate's `default`
    (0.7) is the fallback for a model without an override; for
    similarity it drops every pm_v1 candidate. Only qwen2.5:7b,
    llama3.1:8b and gpt-4o have searched overrides.
29. **The injector's fixed token budget crowds out profile and task
    context (Subtask 16).** `max_memory_tokens: 2000` is applied after
    the gates with the assistant's own (conversation) memories first;
    conversation memories are ~490 tokens each, so once a user has about
    four, profile and task context stop fitting (injected in 25-33% of
    gates-off trials). Costs ~0.4-0.8 of mean judge score on pm_v1
    (`docs/HEADROOM.md`; pilot T vs C). A fixed filter, not a gate:
    neither the static thresholds nor the learner can see it as such.
30. **Free moves walk thresholds to the edge of the observed data
    (Subtask 16) — MITIGATED (Subtask 16 follow-up).** Free moves are
    now similarity-only and stop one grid step below the lowest scored
    item (`_free_limit`, both proposers); in the second pilot the three
    free moves stopped at 0.34-0.40 and novelty never moved freely.
    Original note: A move across a range the gate never scored is
    accepted without a guardrail. In the pilot it took novelty for
    profile 1.01 -> 0.02 and task_context 1.01 -> 0.62, just above every
    observed first write (profile max_sim 0.0; task 0.50-0.60). Harmless
    there, but a later write above those values would be rejected.
    Needs a bound before the learner is relied on (e.g. keep a margin
    beyond the largest observed score, or require the gate to have seen
    the type's score range); for Subtask 17.
31. **The generic proposer cannot learn displacement harm (Subtask 16)
    — ADDRESSED by the cost-aware proposer (Subtask 16 follow-up, the
    default).** It proposes token-saving tightenings and lets the
    guardrail judge quality; the second pilot tightened conversation
    similarity 0.0 -> 0.68 and novelty 1.01 -> 0.62 (`proposer:
    generic` keeps the limitation). Original note:
    It drops a range only when the memories in it are rarely used
    (usage upper bound <= 0.1). gpt-4o conversation memories are labeled
    used 28-48% of the time (noise-corrected), yet dropping them gains
    +0.43 (pilot C vs T): their cost is displacing profile / task
    context (known issue 29), which a per-memory usage rate does not
    measure. Gate-specific proposers (Subtasks 17-19) need a
    displacement-aware signal (e.g. misses of facts held by memories
    that were kept but not injected).
32. **The pilot ran without the missing-fact judge (Subtask 16) —
    RESOLVED.** `scripts/pilot_runs.py` and the smoke learner mode run
    it on every trial (`--missing-facts all`, gpt-5.4); budget cuts have
    their own fast-loop bin. Original note: The
    harness default is `--missing-facts off`, so no miss events, hence
    no loosening or displacement evidence. Later pilots should run it.
33. **A provider call can hang across a laptop sleep (Subtask 16).** The
    kernel's Azure call waited an hour with no timeout after a sleep.
    Mitigated in `scripts/pilot_runs.py` by a stall watchdog (stop and
    retry a run after 15 minutes without a finished trial); the kernel
    itself sets no per-call timeout.
34. **A cost-aware tightening can drop a memory type used on every
    trial (Subtask 16 follow-up).** The cost-aware proposer has no usage
    requirement, so it tries small-saving tightenings of profile too: in
    the second pilot similarity profile 0.34 -> 0.54 (an estimated 36
    tokens per trial) removed the profile from 98% of trials and cost
    -1.65 until the guardrail rolled it back 60 trials later. That
    window is the whole L3 - C gap (-0.40; post-hoc, outside it -0.01). Candidate
    fixes for Subtask 17: scale `min_token_saving` by the share of
    trials the range would empty of its type, require a usage bound for
    a tightening that removes a type's only memory, or end an obviously
    harmful change early (a sequential guardrail check after 10-20
    trials).
    **Addressed in the simulator (follow-up 2, 2026-10-21):** removal
    guard `cost_benefit` (150 tokens) + early stop (10 trials, margin
    1.0), both default; the always-used pattern goes from 0 / 20 seeds
    to 19 / 20 with pm_v1 / pm_v2 / false rollbacks unchanged or better
    (`docs/BATCH_LOOP.md` "Follow-up 2"). Live confirmation pending
    (`s16pilot3`).
35. **Estimated token savings overstate realized ones (Subtask 16
    follow-up).** In the second pilot 5 of 7 decisions realized less
    than estimated (e.g. -456 estimated vs -60 realized): the estimate
    counts the dropped range's injected tokens, but the budget refills
    part of the space with other memories. Ranking still works
    (simulator correlation 0.94); the size is not reliable.

## Plan change (recorded at the start of Subtask 15)

A new **Subtask 15, "Re-validate the learning signals and the tuned
baseline on pm_v1"**, was inserted before the batch loop. The plan is
now **23 subtasks**; the former Subtasks 15–22 are now **16–23** (the
batch loop is Subtask 16, the memory-stats merge/dedup pass Subtask 19,
the final evaluation Subtask 23). Subtasks 1–14 keep their numbers and
tags. Forward references were renumbered. (References to "Subtask
16/17/18…" in the gate code and its tests, e.g. "Subtask 18c", are the
pre-plan MANIFEST numbering and were left alone, as were the historical
numbers in `GATE_LEARNER_INVESTIGATION_REPORT.md`.) Subtask 14 showed the
usage labeler, the miss signal and the qwen tuned thresholds were not
usable on pm_v1 (Known issues 23 and 24, the plan note below).

## Plan change (recorded at the start of Subtask 12)

A new **Subtask 13, "Fixed benchmark dataset and agent upsert fix"**, was
inserted into the plan. The plan is now **22 subtasks**; the former
Subtasks 13–21 are now **14–22**. Subtasks 1–12 keep their numbers and
tags. Forward references were renumbered accordingly (the memory-stats
merge/dedup pass, formerly Subtask 17, is now Subtask 18). Subtask 13
is expected to address Known issues 7 and 8 (non-reproducible synthetic data; profile
re-creation).

## Subtask progression

Sixteen of the plan's 23 subtasks are done. Tags `subtask-01 … subtask-16` mark the
final commit of each (mapping in the Tags section). "Live-check evidence"
links the subtask's design/report doc.

| # | Summary | Status | Live-check evidence |
|---|---------|--------|---------------------|
| 1 | **Investigation.** Gate-learner investigation report plus addendum (chroma metric, injector filters, cerebrum judge). Docs only. | done | `docs/GATE_LEARNER_INVESTIGATION_REPORT.md` |
| 2 | **Routing verification and injector lock-down.** The injector is the sole reward-eligible retrieve gate; gate routing (distance scale, call sites) verified; injector golden-output equivalence test added. | done | `docs/GATE_ROUTING_VERIFICATION.md` |
| 3 | **Native Mem0 provider mode.** `memory.mem0.mode: native` (off-the-shelf Mem0, `infer=True`), extraction-token capture by wrapping the provider client, all kernel gates bypassed. | done | `docs/MEM0_NATIVE_MODE.md` |
| 4 | **Write-request context.** `MemoryManager._resolve_llm_core`; profile/task/conversation writes carry `trial_id` + `llm_core` so gates key on the run's model, not `"unknown"`. | done | `docs/WRITE_REQUEST_CONTEXT.md` |
| 5 | **Context window and SDK guard.** Ollama `num_ctx` exposure (`llms.context_window`) wired through the LiteLLM path and the Mem0 provider clients; SDK-consistency guard. | done | `docs/OLLAMA_CONTEXT_WINDOW.md` |
| 6 | **Pluggable `GatePolicy` selector** (`memory.gate_policy.mode`: none/static/linucb/learner); behavior-preserving refactor proven by a byte-identical golden across all four modes. | done | `docs/GATE_POLICY_INTERFACE.md` |
| 7 | **Persistent SQLite `LearnerStore` sidecar** (`aios/memory/learner/store.py`) — 5 namespace-scoped tables, WAL, schema-versioned, atomic `apply_episode`. NOT wired into any request path. | done | `docs/LEARNER_STORE.md` |
| 8 | **Run-scoped JSONL episode log** (`aios/memory/learner/episodes.py`) — one line per event (write/retrieval/injection/response/reward/store_count), `run_id`-scoped, fixed-tiktoken token convention. Off the request path. | done | `docs/EPISODE_LOG.md` |
| 9 | **Dev monitoring (this subtask).** Episode invariant checker + end-to-end smoke suite + this status tracker + subtask tags. No behavior change. | done | this file; `scripts/e2e_smoke.py`, `scripts/check_episodes.py` |
| 10 | **Usage labeler + held-out validation.** Post-response usage labeler (`aios/memory/learner/usage.py`); held-out 70/30 validation with known negatives; decision (g) gate re-search grids. | done | `docs/USAGE_LABELER.md` |
| 11 | **Missing-fact judge + miss attribution.** The second (loosening) learning signal: a separate GPT-5.4 judge finds relevant-but-absent facts; `attribute_misses` assigns each to where it was lost (never_written → injected_unused), matching on the fact sentence or its bare value; the first `EpisodeLogger.subscribe` consumer emits `miss` events. Follow-up fixed the `trial_id` join bug that hid every `retrieval_gate` attribution. No change to the 3 scores/prompt, gates, or injected content. | done | `docs/MISS_ATTRIBUTION.md` |
| 12 | **Write-path tiers.** Fact typing on write events (observation only); shadow store for rejected writes (LearnerStore schema v2); probation tier (off by default, static/learner modes only) with promotion on use and expiry into shadow; `memory.write_tiers` config; `--probation-pass` smoke run. Mechanism only — no boundary is learned yet, and the defaults change no decision. | done | `docs/WRITE_TIERS.md` |
| 13 | **Fixed benchmark dataset and agent upsert fix.** Versioned dataset pm_v1 (40 users × 12, gpt-4o, dev/test 20/20, resumable generation) replayed by the harness and the smoke suite; ProfileAgent/TaskAgent update their memory in place (the kernel now dispatches `retrieve_memory_raw`); Mem0 `get_all` uncapped; kernel-mode retrieval ranked by similarity before `k`; `update` / `noop` write events. | done | `docs/BENCHMARK_DATASET.md` |
| 14 | **Fast loop (per-trial statistics) + Cerebrum test triage.** LearnerStore schema v3 (memory / fact-type / gate-bin / trial statistics, exact and arrival-order-free, discounted copies); `fast_loop.py` update rule + background subscriber + replay; noise-corrected estimators; simulator + simulation tests; checker / smoke `fast_loop` checks. Observation only, off by default. Cerebrum `tests/agents` green with a live-kernel guard. | done | `docs/FAST_LOOP.md` |
| 16 | **Batch loop with guardrail, rollback, exploration; milestone pilot (gpt-4o).** Per-memory-type static thresholds; headroom on pm_v1 (profile + task only: +0.76 qwen / +0.72 gpt-4o over gates-off); `batch_loop.py` (proposer, framework limits, bootstrap guardrail 40 vs 80 / epsilon 0.25, rollback + cooldown, exploration) and `gate_policy.mode: learner`; schema v4; closed-loop simulator tests; smoke learner mode. First pilot: learner safe (L3 vs T -0.03) but learned nothing (all free moves). Follow-up: cost-aware proposer, free-move batching, miss judge on, fixed cumulative anchor (margin 0.35); second pilot: L3 vs T -0.01 with 85% fewer block tokens, conversation tightened, L3 vs C -0.40, all of it from one rolled-back profile tightening (post-hoc: outside it -0.01). Must PASS, Target FAIL. qwen pilot pending review. | done | `docs/BATCH_LOOP.md`, `docs/HEADROOM.md` |
| 15 | **Re-validate the learning signals and the tuned baseline on pm_v1.** Retrieval thresholds logged; usage labeler v2 (memory-specific features; held-out BA vs same-user hard negatives 0.887 / 0.901 / 0.979); missing-fact judge re-measured on pm_v1 (decoy false-relevance 52.5%) and miss weights updated; readable profile labels; decision (g) grids re-derived; session-mode coordinate re-search: similarity 0.0 for all models. | done | `docs/USAGE_LABELER.md`, `docs/MISS_ATTRIBUTION.md`, `docs/TUNED_BASELINE.md` |

### Per-subtask detail (status / commits / tests / known-or-deferred)

- **Subtask 1 — Investigation.** AIOS `e23ec97` (gate learner
  investigation report), `7d65fd3` (addendum: chroma metric, injector
  filters, cerebrum judge) — tag on `7d65fd3`. `e23ec97` is the first
  commit of the plan; everything before it is pre-plan history. Evidence:
  `GATE_LEARNER_INVESTIGATION_REPORT.md`. Docs only (no code or tests).
- **Subtask 2 — Routing verification and injector lock-down.** AIOS
  `c3b1124` (verify gate routing, lock down fixed injector filters),
  `34d8f28` (complete routing verification: distance scale, call sites,
  per-condition pilots), `a75176e` (injector golden-output equivalence
  test + routing follow-up) — tag on `a75176e`. Evidence:
  `GATE_ROUTING_VERIFICATION.md`. Tests:
  `test_injector_golden_equivalence.py` (golden, must stay unchanged).
- **Subtask 3 — Native Mem0 mode.** AIOS `9635941` (native provider mode
  with extraction token capture), `aff95b8` (capture exact extraction
  usage by wrapping the provider client), `89469c7` (follow-up: drop
  scenario, provider tests, token breakdown) — tag on `89469c7`.
  Cerebrum: harness unaffected. Evidence: `MEM0_NATIVE_MODE.md`. Tests:
  `tests/modules/memory/test_mem0_provider*.py`. Decision (b) Mem0 2.0.0
  pinned = done.
- **Subtask 4 — Write-request context.** AIOS `17d42cb` (carry model and
  trial_id on every memory write), `0739a1a` (repair stale memory mocks
  and fixtures) — tag on `0739a1a`. Cerebrum `2f74513` (pass trial_id +
  model on agent memory writes) — Cerebrum `subtask-04` tag. Evidence:
  `WRITE_REQUEST_CONTEXT.md`. Deferred: per-trial attribution of native
  extraction usage (keyed `trial_id=None` for SDK-agent writes).
- **Subtask 5 — Context window and SDK guard.** AIOS `951a7f8` (explicit
  Ollama context window for all local-model calls), `d8f5064` (guard
  against a stale installed Cerebrum SDK), `ae74fdf` (clarify
  context-window exposure evidence) — tag on `ae74fdf`. No Cerebrum
  commits or tag. Evidence: `OLLAMA_CONTEXT_WINDOW.md`. Tests:
  `tests/modules/llm/test_ollama_context_window.py`, `tests/environment/`.
- **Subtask 6 — GatePolicy interface.** AIOS `8304330` (pluggable
  GatePolicy interface), `591a3d8` (restore pre-refactor gate log
  output), `9e42487` (gate-policy log and test audit) — tag on `9e42487`.
  No Cerebrum commits or tag. Evidence: `GATE_POLICY_INTERFACE.md`.
  Tests: `test_gate_policy_golden_equivalence.py` (golden, must stay
  unchanged).
- **Subtask 7 — Learner store.** AIOS `31a2cb4` (reject conflicting
  `gate_policy.mode` and legacy flags), `ec67b5e` (update policy_pilot
  for GatePolicy), `f63f6ae` (sidecar learned-state store), `9ee6341`
  (document the store) — tag on `9ee6341`. Cerebrum `1bb30ac` (explicit
  gate policy mode in threshold search) — Cerebrum `subtask-07` tag.
  Evidence: `LEARNER_STORE.md`. Tests:
  `tests/modules/memory/test_learner_store.py`. Not wired into any
  request path yet (by design).
- **Subtask 8 — Episode log.** AIOS `d47a857` (parse resolved_user_id
  injection lines), `8679097` (run-scoped episode log with per-source
  token accounting), `9b605ed` (episode log, token convention,
  similarity distributions), `fb3e009` (complete episode write,
  injection, and redundancy detail) — tag on `fb3e009`. Cerebrum
  `b2b3815`, `e788303`, `3e9c36e`, `1326c44` (parse resolved_user_id;
  thread `run_id`; scope store_count user_id) — Cerebrum `subtask-08`
  tag on `1326c44`. Evidence: `EPISODE_LOG.md`. Tests: episode-log unit
  tests. Known: no Cerebrum unit tests cover the harness paths changed
  here (see Known issues).
- **Subtask 9 — dev monitoring (this subtask).** AIOS: new
  `scripts/check_episodes.py`, `scripts/e2e_smoke.py`, this file (moved
  from the repo root), steering updates; config backup/restore only.
  Cerebrum: harness invocation only. Tests:
  `tests/modules/memory/test_check_episodes.py` (good log passes; each
  invariant violation caught individually). Both golden tests unchanged.
- **Subtask 10 — usage labeler + held-out validation.** AIOS commits
  through `2525ebe` (`24c91d8`, `9ae6755`, `ffd6d84`, `568927d`,
  `40480b6`, `568d4fe`). Tests: `test_usage_labeler.py`,
  `test_check_episodes.py`'s sibling fixture. See the Subtask-10 outcome
  section below.
- **Subtask 11 — missing-fact judge + miss attribution.** AIOS:
  `aios/memory/learner/attribution.py` (pure `attribute_misses`, six
  ordered categories), `aios/memory/learner/miss_subscriber.py` (first
  `EpisodeLogger.subscribe` consumer), `episodes.py` `log_miss` + write
  `memory_text` (incl. rejects) + retrieval candidate `text`,
  `scripts/episodes.py` offline fold + `--attribute-offline`,
  `scripts/check_episodes.py` `miss_events` check, `scripts/e2e_smoke.py`
  `--missing-facts` pass; wired in `runtime/launch.py`. Cerebrum:
  `benchmarks/shared_memory/facts.py` (deterministic inventory + decoys),
  `judge.py::MissingFactJudge` (separate GPT-5.4 call; LLMJudge
  untouched), `run_evaluation.py` `--missing-facts` /
  `--missing-facts-model`. Tests: `test_miss_attribution.py`,
  `test_check_episodes.py::MissEventsCheckTest` (AIOS),
  `test_missing_facts.py` (Cerebrum, incl. the pinned-hash
  scoring-prompt-unchanged test). Evidence: `docs/MISS_ATTRIBUTION.md`.
  The 3 scores/prompt, gate decisions, and injected content are
  unchanged; both goldens unchanged. See the Subtask-11 outcome section
  below for the follow-up fixes and corrected numbers.
- **Subtask 12 — write-path tiers.** AIOS only (no Cerebrum change).
  `aios/memory/learner/fact_types.py` (pure `type_write`),
  `aios/memory/learner/write_tiers.py` (`WriteTiersConfig`,
  `WriteTierSubscriber`, `register_write_tiers`, the static/learner-only
  probation rule), `store.py` schema v2 (`shadow_memories`, probation
  columns, in-place v1→v2 migration), `episodes.py` (write-event tier
  fields, `tier` event), `attribution.py` (`shadow:<id>`, expired
  probation memories), `manager.py` (`_write_tier_info`,
  `_probation_admits`, `_init_write_tiers`, `set_memory_tier`,
  `delete_memory`), `providers/mem0.py` (`tier` metadata,
  `set_user_memory_metadata`, `delete_user_memory`), wired in
  `runtime/launch.py`. Scripts: `fact_type_report.py` (new),
  `episodes.py`, `check_episodes.py` (`write_tiers` invariant),
  `learner_store.py`, `e2e_smoke.py` (`shadow_store`,
  `--probation-pass`). Tests: `test_fact_types.py`,
  `test_write_tiers.py`, `test_promotion_metadata.py` (real Mem0 +
  Chroma), `test_e2e_smoke_probation.py`. Evidence:
  `docs/WRITE_TIERS.md`. Both goldens unchanged. See the Subtask-12
  outcome section below.
- **Subtask 13 — fixed benchmark dataset and agent upsert fix.** AIOS
  `f0c6a52` (Mem0 `get_all` uncapped), `209d432` (dispatch
  `retrieve_memory_raw`; explicit error for unhandled memory ops),
  `f46fef6` (rank retrieval candidates before truncating), `717d7b6`
  (`update` / `noop` write events, `_update_memory`), `f9dbde5` (smoke
  suite on the fixed dataset + `upsert_single_memory` check), `1dd7a01`
  (`scripts/gate_signal_report.py`), and the closing `docs:` commit
  (the `subtask-13` tag). Cerebrum `cb81415` (agents upsert in place),
  `50cc3a6` (dataset module, dev/test split, `--dataset` / `--split`),
  `e108d5a` (resumable generation), `c37dd24` (create the dataset
  directory), `078a886` (pm_v1), and `ccabd00` (`docs:`, the
  Cerebrum `subtask-13` tag). Tests: `test_mem0_get_all_cap.py`,
  `test_mem0_retrieval_ranking.py`, `test_memory_update_path.py`,
  `test_memory_query_dispatch.py`,
  `test_e2e_smoke_dataset.py`, `test_gate_signal_report.py` (AIOS);
  `test_agent_upsert*.py`, `test_benchmark_dataset.py` (Cerebrum).
  Evidence: `docs/BENCHMARK_DATASET.md`, the Subtask-13 outcome below.
  Both goldens unchanged.
- **Subtask 14 — fast loop + Cerebrum test triage.** AIOS `274b2a3`
  (schema v3, `fast_loop.py`, `scripts/fast_loop.py`, config keys),
  `1adf78e` (estimators, simulator, summarize section), `62fae94`
  (one-sided intervals at 0 / n), `dd2eef0` (checker `fast_loop` check,
  smoke `fast_loop_replay_equal`), `ad5a002` (redundancy drops passed the
  similarity gate; attribution fix), and the closing `docs(learner):`
  commit (the `subtask-14` tag). Cerebrum `d46e95e` (test repair,
  live-kernel guard, `mem0_default` trial_id fix; the Cerebrum
  `subtask-14` tag). Tests: `test_fast_loop.py`, `test_fast_loop_sim.py`,
  `test_estimators.py`, `test_e2e_smoke_fast_loop.py`, the redundancy
  test in `test_miss_attribution.py` (AIOS); `tests/conftest.py`,
  `test_live_kernel_guard.py`, rewritten `test_mem0_default_unit.py`
  (Cerebrum). Evidence: `docs/FAST_LOOP.md`, the Subtask-14 outcome
  below. Both goldens unchanged.
- **Subtask 16 — batch loop + milestone pilot.** AIOS `fa640af`
  (per-memory-type static thresholds), `059f358` / `bbcf421` /
  `98edb58` (headroom driver and report), `f92b8f0` (batch loop,
  learner mode, schema v4), `d9ecc24` (closed-loop simulator and tests),
  `0694a4f` (checker / episodes / summarize / smoke learner mode),
  `49adee6` (guardrail defaults 40 vs 80 / 0.25), `e9b7bd4`
  (pre-registered pilot criteria), pilot driver and report commits, and
  the closing `docs:` commit (the `subtask-16` tag). Cerebrum `776d2a6`
  (`kernel_shared_learner`; the Cerebrum `subtask-16` tag). Tests:
  `test_per_type_thresholds.py`, `test_batch_loop.py`,
  `test_batch_loop_sim.py`, `test_e2e_smoke_learner.py`,
  `test_pilot_runs.py`, `test_pilot_report.py` (AIOS);
  `test_kernel_shared_learner.py` (Cerebrum). Evidence:
  `docs/BATCH_LOOP.md`, `docs/HEADROOM.md`, the Subtask-16 outcome
  below. Both goldens unchanged.

## Open decisions

| id | decision | disposition |
|----|----------|-------------|
| (a) | bandit disposition (keep LinUCB vs replace with the learner) | **open** |
| (b) | pin Mem0 2.0.0 | **done** |
| (c) | rewiring verification (gate routing / call sites) | **done** |
| (d) | δ (delta) initialization for the gate learner | **open** |
| (e) | static "all-mechanisms" variant | **reopened** — exact-duplicate profile writes make a dedup-aware baseline necessary (see Known issue 1). Subtask 16: per-memory-type static thresholds now exist (`{llm_core, memory_type, value}` overrides), so a per-type static baseline (the pilot's oracle C) can be expressed; whether the final evaluation uses it stays open |
| (f) | baseline option (which baseline to compare against) | **chosen: option 3** |
| (g) | gate re-search grids | **re-derived (Subtask 15)** on pm_v1 dev, 4 users x 12 per model, permissive static runs, by the rule similarity {0.0, p25, p50, p75, p90}, novelty and redundancy {p50, p75, p90, 0.99, 1.01}: qwen sim {0, 0.526, 0.581, 0.614, 0.643} / nov {0.967, 0.99, 0.994, 0.998, 1.01} / red {0.766, 0.889, 0.979, 0.99, 1.01}; llama sim {0, 0.509, 0.571, 0.584, 0.612} / nov {0.967, 0.988, 0.99, 0.994, 1.01} / red {0.756, 0.894, 0.947, 0.99, 1.01}; gpt-4o sim {0, 0.52, 0.562, 0.591, 0.605} / nov {0.953, 0.967, 0.974, 0.99, 1.01} / red {0.771, 0.863, 0.907, 0.99, 1.01}. Tables in `docs/USAGE_LABELER.md`. Re-search done (Step 5): winners in `docs/TUNED_BASELINE.md` |
| (h) | extraction model (which model runs native Mem0 fact extraction) | **model-under-test recommended, awaiting confirmation** |
| (i) | should the learned write gate filter UPDATES per field? Updates are applied ungated today (Subtask 13); a per-field gate would let the learner drop low-value field changes | **open** — for Subtask 17 |

## Known issues

1. **Two known-broken scripts.** `scripts/policy_pilot.py` and
   companion verification scripts predate the GatePolicy refactor /
   action-space extensions and are not kept green; treat their output as
   historical. (The authoritative mechanisms live in the kernel + the
   smoke suite.)
2. **24 skipped unit tests.** All are environment-gated, not silent
   xfails. Reasons observed: `test_mem0_provider.py` and
   `test_zep_provider.py` are standalone live-service scripts (chained
   `test_*(manager, ...)` helpers driven by `main()`) that require a
   running Ollama (nomic-embed-text + qwen2.5:7b) or the Zep Cloud
   provider + API key; `test_memory.py` is a legacy live-kernel test
   that imports a removed SDK function (`read_memory`) and needs porting;
   the remainder are provider/backend- or network-gated. They skip when
   their backend/credential is unavailable.
3. **Leftover run state in `config.yaml`.** The working `config.yaml`
   (gitignored) is left with `gate_trace.enabled: true` and
   `gate_policy.mode: linucb` from a prior live-verify run. The tracked
   `config.yaml.example` is clean. The smoke suite normalizes gating per
   mode and restores byte-identical, so this does not affect smoke runs,
   but a fresh dev kernel inherits the leftover flags. Baseline sha256
   of the working `config.yaml` as of Subtask 15 (live runs restore to
   it): `b499756713907e54d8dc02953aa1311b51220bf0aaef36d221241186f6e3f5e4`
   (Subtask 14: `3c9593ef…3f000f`)
   (Subtask 15 changes: re-searched static overrides, labeler v2, the
   pm_v1 weights; Subtask 13:
   `38fa0c62…6a34c8`; Subtask 14 added the
   `memory.gate_learner.fast_loop` / `miss_weights` / `labeler_noise`
   keys with their defaults, nothing else).
4. **No Cerebrum unit tests for the harness paths changed in Subtasks 4
   and 8** (trial_id/model passthrough on writes; run_id threading +
   store_count user scoping). These are exercised end-to-end by the
   smoke suite but have no Cerebrum-side unit coverage.
5. **The kernel can die silently during data collection.** Long harness
   runs have occasionally lost the kernel without a clean error in the
   harness output; the smoke suite's per-mode kernel-log ERROR/traceback
   scan is the guard added here.
6. **llama3.1:8b instability.** Intermittent empty responses through the
   kernel's LiteLLM→Ollama path, and a high synthetic-data-generation
   failure rate (JSON parse failures) in the harness. Pre-existing;
   llama results are the least reliable.
7. **Non-reproducible synthetic data — RESOLVED (Subtask 13).** Was:
   users generated by the model under test at temperature 1.0 with no
   seed, fresh every run. Now the harness and the smoke suite replay the
   fixed dataset pm_v1 (`docs/BENCHMARK_DATASET.md`); two runs on the
   same split get identical trial data (verified, Subtask-13 outcome).
   What remains: `--no-dataset` / runs without `--dataset` still
   generate per run, and the assistant and judge are still sampled, so
   responses and scores are not deterministic.
8. **Profile re-creation — RESOLVED (Subtask 13).** Cause: the kernel
   never dispatched `retrieve_memory_raw` (`SyscallExecutor` returned
   HTTP 200 `null`), so the agents' existence check always came back
   empty and they created a new profile and task_context memory every
   interaction (broken from Cerebrum `0b217a9`, 2026-09-15). Fixed by
   AIOS `209d432` (dispatch) and Cerebrum `cb81415` (upsert in place,
   full-store existence check, key normalization). Every run between
   2026-09-15 and Subtask 13 stored duplicate profile and task_context
   memories; all results before Subtask 13 used per-run generated users
   and storage-order candidates.

9. **The missing-fact judge is noisy.** 25% of cross-user decoys are
   judged relevant (response-style facts almost always), and a quarter
   of real facts change missing/not-missing between replicate judge
   calls at temperature 0. `miss` events are a soft signal. The miss
   signal must be consumed **in aggregate**: pooled across trials,
   weighted by per-fact-type reliability, with style facts excluded.
   Single-trial miss verdicts flip 24% of the time. See the Subtask-11
   outcome.
10. **Episode logs written before the Subtask-11 follow-up hold int
    `trial_id`s** on reward/store_count events (and no `value` on
    missing facts). Readers of old logs must coerce `trial_id` to `str`;
    new logs are uniform.
11. **`test_extractor_thread_carries_run_id_trial_id` times out when run
    in isolation** (`-k`), because the extractor thread's cold imports
    exceed its 5 s wait; it passes in the full file and the full suite.
12. **Profile writes that differ only in the `user_name` / `name` key
    look changed.** The ProfileAgent spells the name field both ways.
    Such a write scores about 0.96 similarity to the stored profile (not
    1.0), is typed `profile:multi` (`fields_changed = ["name",
    "user_name"]`; keys are deliberately not aliased), and with a
    probation band reaching 0.96 it is admitted on probation as if it
    were a real update (seen in the probation smoke pass at band 0.4; at
    the live band 0.30 it was rejected into the shadow store). Every
    `profile:multi` write in the Subtask-12 live runs (7 of 7) is this
    case. **RESOLVED (Subtask 13):** the agents normalize the JSON to
    the `SyntheticProfile` / `SyntheticTaskContext` keys before writing
    (`KEY_ALIASES`, e.g. `name` → `user_name`), and an unchanged profile
    is now a `noop` update, not a new write.
13. **Probation does nothing useful under the tuned qwen similarity
    threshold (0.9).** Nothing is injected at that threshold, so a
    probation memory can never be labeled used and can only expire.
    Promotion was only observed with the similarity threshold lowered to
    0.51 (Subtask-12 live run (c)).
14. **Probation is not available under `linucb`.** A band > 0 there logs
    a startup WARNING and is ignored, because a probation admit would be
    credited to the bandit as an admit by an arm that rejected. Enabling
    it needs a decision on what reward a probation outcome earns.
15. **Three test modules outside the unit suite fail to collect**
    (`tests/modules/llm/openai/test_concurrent.py`, `test_single.py`,
    `tests/modules/storage/storage_api_test.py`:
    `ModuleNotFoundError: fakeredis`). Pre-existing and unrelated to the
    memory work; `pytest tests/` stops on them, the unit-suite command
    above does not include them.
16. **Mem0 `get_all` was capped at 20 rows (fixed in Subtask 13).** Mem0
    2.0.0's `get_all` returns at most `top_k=20` rows by default and
    every kernel-mode read used the default. For a user with more than 20
    stored memories this hid the 21st+ memory (in storage order) from
    retrieval candidates, from the novelty probe, from
    `retrieve_memory_raw` (the agents' upsert existence check) and from
    `store_count`, and made every write past the 20th wait the full 10 s
    `_await_searchable` timeout. Native mode (`search(top_k=k)`) was not
    affected. All five `get_all` calls now pass
    `Mem0Provider._GET_ALL_TOP_K`.
    **Related date range:** the agents' upsert existence check was
    broken from Cerebrum `0b217a9` (2026-09-15) until Subtask 13 (Known
    issue 8: the kernel never dispatched `retrieve_memory_raw`), so every
    run in that period stored a new profile and a new task_context memory
    per interaction. Those duplicates are why stores reached 20 so
    quickly.
    **Impact on saved runs** (a gates-off session writes 3 memories per
    interaction, so it crosses 20 during its 7th interaction):
    - *Confirmed from episode logs (admitted writes > 20):*
      `s9_data_gpt4o_b` and `s9_data_qwen_b` (2 users x 8 interactions
      each, 24 admitted writes per user). `store_count` reads 20 where
      the store held 21 and 24; candidates stop growing at 14 on the last
      two trials of each user. These runs fed the Subtask 9/10
      usage-labeler pairs: the labels on the pairs are valid, but the
      injected sets of those 4 late trials were drawn from a truncated
      candidate list. `kernel-393dfe3ceab9` and `kernel-671eaea3b2ed`
      (`scripts/validate_usage_labeler.py`, one synthetic user with 600+
      writes) retrieved from the first 20 rows only.
    - *Possible, not verifiable (no episode log; 7 or more interactions
      per session under a gated condition, so the admitted count is
      unknown):* `adaptive_report_v2_accum/*` (i10, i15),
      `kernel_shared_adaptive_realscale`, `kernel_shared_adaptive_rerun`,
      `clean_combined_pilot*`, `subtask4_2x10_clean`,
      `subtask4_fresh_1x15`, `session_pilot_3x12_gpt`, `s18d_v3_verify`,
      `s24_p2c_optd_verify`. Affected metrics, if a user did cross 20:
      judge scores and injected counts of the late trials, and the
      novelty decisions (and LinUCB novelty rewards) of late writes.
    - *Not affected:* every single-interaction result set (the
      `*_report_v2` baselines, `threshold_search_full`, the four-method
      comparison), every 5-interaction run (Subtasks 9-11, at most 15
      writes per user), the Subtask-12 live runs (at most 13 admitted
      writes per user) and all smoke runs.
17. **Kernel-mode retrieval was not similarity-ranked before `k` was
    applied (fixed in Subtask 13).** `Mem0Provider.retrieve_memory`
    returned the first `k` rows of `get_all` in storage order, and the
    injector asks for `k = max_injected_memories` (5) of the user's own
    memories and 20 shared ones. Once a user had more memories than that,
    the newer ones never became candidates, whatever their similarity.
    It now scores every row the caller can see (after the sharing
    filter), sorts by similarity descending (ties and unscored rows keep
    storage order) and then takes `k`; the `k` values are unchanged.
    **This changes baseline behavior for every kernel mode** (`none`,
    `static`, `linucb`): the injected memories of any user with more
    than 5 own or 20 shared memories differ from before. Native mode is
    unchanged. **All results before Subtask 13 used storage-order
    candidates.** Both golden tests are unchanged (they use stub
    providers).
18. **Cerebrum `tests/agents` was not green — RESOLVED (Subtask 14).**
    Now 376 passed, 2 skipped (opt-in online), 6 xfailed (strict), 0
    failed. Outcome per row of the table below: the `trial_id` mocks and
    `test_results_props` were stale and were updated;
    `test_mem0_default_unit` was rewritten for the current path
    (`AgentPipeline(share_memory=False)`, no `mem0.Memory`).
    `retrieved_context_count` is None for `mem0_default` on success and
    on error, like every kernel tier (it counts external-baseline
    chunks), so the error-path asserts did not apply. A real bug was found
    next to it instead: `_run_mem0_default` dropped `trial_id` / `run_id`
    (fixed, test fails before). The write-barrier bug-demonstration
    tests are `xfail(strict=True)`; `test_ollama.py` is opt-in
    (`CEREBRUM_ONLINE_TESTS=1`). Flakes: `test_naive_concat_props`
    failed on Hypothesis's 200 ms deadline when one `config.json` read on
    the iCloud path stalled (reproduced with an injected 250 ms stall;
    `deadline=None` + regression test); `test_summary_props` (found in
    this triage) matched rows by prefix, so the generated baseline name
    `"ke"` parsed the `kernel_shared` row (exact match, example pinned).
    Cerebrum `d46e95e`. Original triage table (pre-fix): `../Cerebrum/.venv/bin/python -m pytest tests/agents`
    before Subtask 13: 17 failed + 2 errors; after: **15 failed + 2
    errors, 358 passed, none new** (the two fixed are the upsert tests,
    which patched a function the agents no longer import). An earlier
    count of "31 before, 29 after" included 12 captured log lines and
    was wrong. Not fixed in Subtask 13. Guesses, one line each:

    | test | failure | guess |
    |------|---------|-------|
    | `run-single-agent/test_ollama.py::test_all_agents_from_agenthub` (ERROR) | HTTP 500 from `app.aios.foundation/cerebrum/get_all_agents` | **external service**: needs the public agent hub; not a unit test |
    | `run-single-agent/test_ollama.py::test_all_agents_from_local_folder` (ERROR) | same fixture, same HTTP 500 | **external service** |
    | `test_kernel_shared_preservation.py::test_kernel_shared_via_run_trial_calls_agent_pipeline` | mock `tracking_run()` got unexpected keyword `trial_id` | **stale test**: mock predates the `trial_id` / `run_id` arguments (Subtasks 4, 8) |
    | `test_kernel_shared_preservation.py::test_kernel_shared_method_user_id_scoping` | same `trial_id` TypeError | **stale test** |
    | `test_unified_trial_data_props.py::test_same_trial_data_passed_to_all_methods` | `kernel_shared` called 0 times (mock `run_trial` rejects `trial_id`, the trial is recorded as failed) | **stale test** |
    | `test_mem0_default_unit.py::test_add_called_before_search` | `memory.add` was never called | **stale test (likely)**: patches `mem0.Memory`, which the `mem0_default` path no longer seems to construct; confirm the path still writes |
    | `test_mem0_default_unit.py::test_add_called_twice_before_search` | 0 `add` calls, expected 2 | **stale test (likely)**, same cause |
    | `test_mem0_default_unit.py::test_add_exception_sets_retrieved_context_count_zero` | `retrieved_context_count` is `None`, expected 0 | **possible real bug**: either the mock is bypassed (same cause as above) or the error path stopped setting the count |
    | `test_mem0_default_unit.py::test_search_exception_sets_retrieved_context_count_zero` | `retrieved_context_count` is `None`, expected 0 | **possible real bug**, same as above |
    | `test_results_props.py::test_summary_mean_and_std_match_statistics_module` | `memory_private` mean 0.0, expected 0.5 | **stale test**: `compute_summary_statistics` deliberately reads `effective_memory_counts(trial)` (the reconciled source) instead of the per-trial `memory_counts` the test still mirrors |
    | `test_results_props.py::test_single_element_std_is_zero` | `memory_private` mean 0.0, expected 1.0 | **stale test**, same cause |
    | `test_kernel_write_barrier_bug_condition.py::test_e_hypothesis_property` | injected set empty, expected the shared write | **intentional bug-demonstration test**: simulates the pre-barrier kernel in-process and is written to fail on it |
    | `test_write_barrier_bug_condition.py::test_a_fast_inference_race` | injected count 0, expected 2 | **intentional bug-demonstration test** (the file header says it MUST FAIL on the unfixed kernel; it models the race itself, not the real kernel) |
    | `test_write_barrier_bug_condition.py::test_b_slow_inference_nondeterminism` | 32 of 50 iterations succeed | **intentional bug-demonstration test** |
    | `test_write_barrier_bug_condition.py::test_c_rerun_determinism` | all 50 runs inject 0 | **intentional bug-demonstration test** |
    | `test_write_barrier_bug_condition.py::test_d_mixed_sharing_policy` | injected count 0, expected 2 | **intentional bug-demonstration test** |
    | `test_write_barrier_bug_condition.py::test_e_hypothesis_pbt_race_condition` | injected count 0, expected 1 | **intentional bug-demonstration test** |

    `test_naive_concat_props.py::test_method_is_naive_concat` failed in
    one of three full runs and passed in the other two (a hypothesis
    property test): **flaky**, cause not looked at.

19. **Cerebrum tests that reach a live kernel on port 8000 — RESOLVED
    (Subtask 14).** `../Cerebrum/tests/conftest.py` blocks socket
    connections to the kernel address unless a test is marked
    `live_kernel` and `CEREBRUM_LIVE_KERNEL_TESTS=1` is set; an unmarked
    test that tries fails ("tried to reach the AIOS kernel"). Tests that
    reached it: `test_mem0_default_kernel_memory::test_mem0_default_full_pipeline_writes_private_memories`
    (patched only `cerebrum.memory.apis`, so the agents' real calls went
    through: the `test_user_abc` collection; its asserts were vacuous),
    the old `test_mem0_default_unit` tests (`eve_davis`), and the four
    `test_unified_trial_data_props` tests (report_reward POSTs). All now
    mock the client. With a dummy server on port 8000, three full runs of
    the default suite sent it **zero** connections. Original note: Some
    `tests/agents` tests send real requests when a kernel is up: during
    the 2026-10-08 pm_v1 generation attempt they created
    `mem0_memories_eve_davis_mem0_default` and
    `mem0_memories_test_user_abc_mem0_default` in the dev store (both
    dropped in Subtask 13). They must be isolated (mock the transport or
    skip without an explicit opt-in); scheduled for the Subtask 14 test
    triage. Until then, never run the Cerebrum suite while a kernel is
    listening on port 8000.
20. **A lid close on battery sleeps the Mac despite `caffeinate`.**
    Both interrupted Subtask-13 live runs (2026-10-08 generation;
    2026-10-13 smoke suite, `native` + probation failed with "kernel did
    not become ready") were clamshell sleeps on battery; `caffeinate
    -dims` does not prevent them. Run long jobs detached, on power, lid
    open; check `pmset -g log` after any unexplained failure.

21. **Retrieval episode events never carried the similarity threshold
    — RESOLVED (Subtask 15, AIOS `20378c7`).** They now log the applied
    similarity and redundancy thresholds (null only when no gate ran);
    checker invariant `retrieval_threshold`. Original note:
    `ContextInjector._log_retrieval_episode` always writes
    `threshold: null`, also under static / linucb gating (found in
    Subtask 14). Kept / dropped are derivable from `kept_ids`, which the
    fast loop uses; the threshold value itself is not in the log.
22. **Native smoke can fail `kernel_log_clean` on a Mem0 extraction
    parse error.** qwen2.5:7b sometimes returns malformed JSON to Mem0's
    own extractor (`mem0.memory.main - ERROR - Error parsing extraction
    response`); seen once in the Subtask-14 smoke run, the native re-run
    passed. The small-model extraction limitation in
    `memory-providers.md`.

23. **The usage labeler marked every injected memory "used" on pm_v1 —
    RESOLVED (Subtask 15).** Labeler v2 (memory-specific features)
    reaches leave-one-user-out balanced accuracy 0.877 / 0.904 / 0.979
    (conversation / profile / task_context) against same-user hard
    negatives; v1 labeled 92-98% of them used. `docs/USAGE_LABELER.md`.
    Original note: Subtask-14 live run (a): 124 / 124; (b): 31 / 31;
    the Subtask-13 logs: 73 / 73. The lexical rule (>= 0.35) fires on all
    of them (minimum lexical overlap 0.44-0.68 by memory type): a fixed
    user's responses reuse the same project vocabulary. Semantic >= 0.70
    alone would label 24 / 124 used. The Subtask-10 FPR / FNR (measured
    on generated users with different-user controls) do not hold here:
    the effective FPR is near 1, so the fast loop's corrected usage rates
    (all 1.0) carry no information on this data. The usage signal needs
    re-validation on pm_v1 (with negatives) before the learner relies on
    it.
24. **Azure was unreachable from this machine — RESOLVED (2026-10-17
    evening; gpt-5.4 and gpt-4o answer again).** The Subtask-14 Step-6
    trials were re-judged offline in Subtask 15 (`docs/MISS_ATTRIBUTION.md`).
    Original note: Every
    gpt-5.4 and gpt-4o call fails with "Access denied due to Virtual
    Network/Firewall rules", so the missing-fact judge did not run in
    the Subtask-14 live runs (no miss events). Needs the resource's
    network rules to allow this machine; the live runs with misses should
    then be repeated.

## Plan note (recorded at the close of Subtask 14)

**The next subtask opens by re-deriving the decision (g) grids** from
gates-off dev runs of all three models (qwen2.5:7b, llama3.1:8b, gpt-4o)
on pm_v1 and **re-running the tuned threshold search**. The current qwen
tuned thresholds inject nothing (Subtask 13 Step 6: similarity 0.9
against best candidate similarities of 0.51-0.65), so the existing
`kernel_shared_tuned` qwen results are not usable as a baseline.
(This became Subtask 15, inserted before the batch loop; see "Plan
change (recorded at the start of Subtask 15)".)

## Corrected duplicate-memory finding (Subtask 10 follow-up)

An earlier draft claimed "all memory types are exact duplicates per
user". **That was an artifact of reading ChromaDB's `documents` field,
which Mem0 leaves `None`** — Mem0 stores the memory text in
`metadata["data"]` (and `metadata["text_lemmatized"]`). Recounting with
the actual text (`metadata["data"]`) per user and memory_type across
`s10_gatesoff_gpt4o` and the `s9_data_*` runs gives:

| memory_type | stored vs distinct (per user) | exact duplicates? |
|-------------|-------------------------------|-------------------|
| **profile** | distinct = 1 (mostly), 2–3 for some qwen/llama users | **YES** — N−1 exact-duplicate extra copies per user |
| **task_context** | distinct = stored (dup_extra = 0) everywhere | **NO** — all distinct; the task context genuinely evolves |
| **conversation** | distinct = stored (dup_extra = 0) everywhere | **NO** — all distinct |

So **only profile memories are exact duplicates**, because the profile is
fixed per session (Known issue 7) and re-created each interaction (Known
issue 8); its re-created copies are byte-identical, which is why the
novelty `max_sim` saturates at 1.0 for profile writes. The
profile-re-creation finding stands as a known issue with its cause still
open. (This also corrects the earlier secondary claim that
task_context/conversation were identical — they are not; that was the
same wrong-field artifact.)

## Subtask 10 outcome

**Hard negatives were dropped** (invalid in gates-off data — see Known
issue 8 / the duplicate-memory note), leaving 664 pairs (349 positive +
315 different-user controls). Pairs are split **70/30 stratified by
(model, memory_type), seed 20**; thresholds are chosen on the 70% train
split and all metrics are read on the held-out 30% test split (n = 200).

- **Thresholds: `usage_labeler` = `semantic 0.70 / lexical 0.35`** (was
  the base-rate-trivial `0.20 / 0.10`), by max balanced accuracy on train
  (train bal acc 0.843).
- **Held-out test vs construction truth:** ROC AUC 0.851, balanced
  accuracy **0.826**, precision 0.763, recall 0.971, specificity 0.680,
  **FPR 0.320 / FNR 0.029**, κ 0.657. Reliable per-model: gpt-4o (bal acc
  0.841, κ 0.683), qwen2.5:7b (0.817, κ 0.629). llama3.1:8b =
  **insufficient negatives** (1 in test).
- **Judge-bias check:** the GPT-5.4 judge marked **33.0%** (104/315) of
  provably-unusable controls as "used", so construction labels are
  authoritative for negatives and the positive labels are judge-noisy.
- **Learner noise estimates (per memory_type FPR/FNR, construction):**
  conversation 0.24/0.04, profile 0.19/0.06, task_context **0.46**/0.02.
- **Blind spots:** `task_context` over-fires (FPR 0.46); profile recall
  0.571 vs the judge (tone/style used-without-surface-overlap).
- **Decision (g) — RESOLVED.** Per-gate re-search grids in
  `docs/USAGE_LABELER.md`; the `1.01` / `0.0` anchors are accepted by the
  config loader and the Cerebrum tuned-search runner (verified).

Full write-up: `docs/USAGE_LABELER.md`.

## Subtask 11 outcome (including the follow-up)

The first live validation reported no `retrieval_gate` attributions and
a 15% decoy false-relevance rate. Review found both were wrong or
under-measured; the follow-up fixed the causes.

- **Root cause of the missing `retrieval_gate`.** `trial_id` was a
  string on write/retrieval/injection/response events and an int on
  reward events, so the miss subscriber never joined a reward to its
  trial's events and attributed with no retrieval or injection context.
  Fixed in the subscriber (`_norm_tid`) **and at the source**:
  `EpisodeLogger._emit` now writes `trial_id` as a string on every event
  (`None` stays `None`). Logs written before this still hold int
  `trial_id`s on reward/store_count.
- **Value matching.** Facts now carry a bare `value` (Cerebrum
  `facts.py`), sent in the missing-facts payload. Attribution matches on
  the sentence (usage-labeler scoring) or on the value (whole word /
  exact substring, case-insensitive), and records `match_rule`. For old
  logs the value is derived offline from the fact text.
- **Corrected distributions** (offline re-attribution of the saved logs):

  | run | as first reported | join fixed | + value matching | + no lexical on conversations (final) |
  |-----|-------------------|------------|------------------|------------------|
  | `s11_tuned` | retrieval_miss 24, write_gate 16, never_written 5 | retrieval_gate 24, write_gate 16, never_written 5 | retrieval_gate 33, write_gate 12 | **retrieval_gate 25, write_gate 20** |
  | `s11_gatesoff2` | retrieval_miss 3 | injected_unused 3 | injected_unused 3 | **injected_unused 3** |

- **Conversation false matches.** 9 next-step facts had matched a
  conversation memory lexically on the fact template's own words ("user",
  "next", "step" in the stored query); none of the conversations
  contained the step. The lexical rule is no longer applied to
  conversation candidates (semantic or value only). All 9 value-rule
  matches are on profile memories, so value matching is not restricted
  by memory type.

  A 15-miss seeded spot-check of `s11_tuned` (table in
  `MISS_ATTRIBUTION.md`, regenerated by
  `scripts/miss_attribution_spotcheck.py`) reads correctly on all 15.
- **Judge reliability, re-measured** on the 10 saved trials without new
  harness runs (Cerebrum `rejudge_missing_facts.py`, gpt-5.4, 60 calls,
  decoys from a 12-persona pool): **decoy false-relevance 30 / 120 =
  25.0%** (was 15.0% on 20 decoys). Response-style decoys are called
  relevant 10 / 11 times; without them 18.3%. Real facts judged relevant
  75.1%; 24% of real facts flip missing/not-missing across replicates.
  The miss signal is noisy and must be a soft nudge. The judge now
  returns a one-line `reason` per fact (audit file only).
- **Smoke-suite teardown.** The kernel's process group is SIGTERMed,
  given 10 s, SIGKILLed, and any descendant outside the group is killed
  by pid; the new `no_kernel_leftover` check verifies nothing remains.
  Final runs: full suite `logs/smoke/20261001_161834`, missing-facts
  passes `20261001_163348` (none, static) and `20261001_164411` (static,
  after the conversation fix) — all OVERALL PASS, no leftovers.
  The old teardown waited only on the group leader, so a child that
  outlived it was never killed.
- **Deferred to Subtask 12:** nothing new. The earlier note that
  splitting `retrieval_gate` from `retrieval_miss` needed injector-path
  candidate capture was a misdiagnosis of the join bug and is withdrawn.

## Subtask 12 outcome

Mechanism only: three write tiers and a fact-type label, with no learned
boundary. With the default config (`probation_band: 0.0`) no gate
decision, stored memory, prompt or injected content changes.

- **Fact typing.** Over the 12 saved logs (97 writes), 16 of 33 profile
  writes are `profile:unchanged` and 5 differ from their predecessor only
  in the `user_name` / `name` key (typed `profile:multi`). No
  single-field type occurs.
- **Shadow store.** Every gated reject is kept; `write_gate` misses now
  carry `shadow:<id>` (9 of 9 in live run (a)).
- **Probation: two changes to the original spec.**
  1. *Static and learner modes only.* Under linucb the novelty decision
     for a near-miss is a reject; admitting it anyway would skip the
     arm's reject reward and record the reject as a non-decisive admit.
     A band > 0 under linucb logs one WARNING and is ignored.
  2. *Idle trials count trials without being KEPT or injected*, not
     "without being retrieved". Mem0 returns stored memories as
     candidates every trial, so under the first rule a probation memory
     that the similarity gate always dropped could neither be promoted
     nor expire (found in the probation smoke run: 7 memories, 12
     candidate appearances, 0 kept).
- **Promotion metadata.** ChromaDB 1.5.8 merges metadata on update, so
  promotion never dropped Mem0's `data` / `user_id` / `memory_type`. The
  real-store test did find that an unknown id was reported as promoted;
  the update is now read–merge–write and returns False for a missing id.
- **Live validation** (qwen2.5:7b, static tuned, 1 user × 8, missing-fact
  judge gpt-5.4; a different synthetic user per run, so qualitative
  only):

  | | (a) band 0.0 | (b) band 0.30, max_trials 3 | (c) as (b) + similarity 0.51 |
  |---|---|---|---|
  | probation admits | 0 | 10 | 4 |
  | promotions / expiries | — | 0 / 5 (`max_trials`) | 1 / 1 (`max_trials`) |
  | rejects → shadow | 21 | 11 | 18 |
  | final store | 3 | 8 | 5 |
  | misses (retrieval_gate / write_gate / injected_unused) | 49 / 9 / 0 | 57 / 7 / 0 | 10 / 1 / 7 |

  Band 0.30 puts 9 of run (a)'s 17 non-duplicate rejects inside the band.
  The mechanism works end to end. The runs do not show whether probation
  helps: (a) and (b) look alike, and the improvement in (c) comes with
  the similarity threshold change. No `max_injections` expiry occurred
  live (unit-tested only).
- **Verification.** Unit suite 630 passed, 24 skipped. Smoke suite plus
  probation pass: PASS (`logs/smoke/20261006_155756`). All three live
  runs passed every smoke check; config restored byte-identical; no
  kernel or scratch collection left.

## Subtask 13 outcome

The harness now replays a fixed dataset and the agents keep one profile
and one task_context memory per user.

- **pm_v1** (`docs/BENCHMARK_DATASET.md`): 40 users × 12 interactions,
  gpt-4o, dev/test 20/20, content sha256 `c88694b2…5d95415`, 831 KB.
  55 attempts, 15 rejected (all duplicate user names), 3.31 task-context
  fields changed per interaction. The first generation attempt
  (2026-10-08) was lost to a clamshell sleep; generation was made
  resumable before the second, which completed in one 35-minute run.
- **Determinism** (qwen2.5:7b, dev, 2 users × 6, `kernel_shared` twice
  with different run ids): the replayed trial data (profile, task
  context, query per trial) is byte-identical (sha256 `e19668e1…` for
  both runs and for the tuned run). Stores and write decisions are
  identical too; only the sampled responses and judge scores differ
  (mean profile/task/integration 4.75/4.75/4.75 vs 5.0/4.92/4.92).
- **Store composition and write decisions** (per user, both users
  alike):

  | run | store (profile / task_context / conversation) | profile | task_context | conversation |
  |-----|-----------------------------------------------|---------|--------------|--------------|
  | kernel_shared a | 1 / 1 / 6 | create 1, noop 5 | create 1, update 5 | create 6 |
  | kernel_shared b | 1 / 1 / 6 | create 1, noop 5 | create 1, update 5 | create 6 |
  | kernel_shared_tuned | 1 / 1 / 1 | create 1, noop 5 | create 1, update 5 | create 1, reject 5 |

  Fact types: 10 of 12 profile writes `profile:unchanged` (all now
  `noop`), every task-context update `task_context:multi`, 0
  `user_name` / `name` mismatches (Known issue 12 gone).
- **Tuned qwen injects nothing.** With the tuned similarity threshold
  0.9 no candidate was kept in any of the 12 trials (best candidate
  similarity 0.51–0.65), so the tuned run scored ~2.2 against ~4.8 with
  gates off. Known issue 13 applies beyond probation; the static grids
  are reopened (decision (g)).
- **Gate-signal percentiles** on the new logs, against the old decision
  (g) numbers: `docs/USAGE_LABELER.md` → "Re-measured on pm_v1". The
  1.0 saturation in novelty `max_sim` is gone; retrieval similarity
  still sits in 0.46–0.65.
- **Verification.** AIOS unit suite 674 passed, 24 skipped; both
  goldens unchanged. Cerebrum `test_benchmark_dataset.py` 22 passed.
  Smoke suite + probation pass on pm_v1 dev: **OVERALL: PASS**
  (`logs/smoke/20261015_155640`); the 2026-10-13 run failed `native`
  and probation only because the Mac slept (Known issue 20). Step-6
  artifacts: `logs/smoke/s13_step6_20261015_161027/`. Config restored to
  the baseline hash after every live run; no kernel or scratch
  collection left.

## Subtask 14 outcome

The fast loop: per-trial statistics in the learner sidecar, observation
only, off by default. Full write-up `docs/FAST_LOOP.md`.

- **Cerebrum test triage** (Known issues 18 and 19 resolved): suite
  green, live-kernel guard, the `mem0_default` trial_id bug, two flakes
  explained and fixed (Cerebrum `d46e95e`).
- **Schema v3** with an in-place v2 migration, tested on two real v2
  sidecars. Raw counts exact; discounted copies recomputed from per-clock
  history so online statistics equal an offline replay byte for byte.
- **Simulation:** corrected usage covers the true usefulness for
  109 / 120 memories (90% intervals); uncorrected bias (FPR - FNR) / 2,
  up to +0.22 (task_context); a planted step at 0.55 is recovered in the
  0.54-0.56 bin; weighted misses ignore style noise; discounted rates
  follow a change point in ~39 trials (raw ~188); online == replay with
  shuffled and duplicated events.
- **Live** (qwen2.5:7b, pm_v1 dev, 3 users x 12; artifacts
  `logs/smoke/s14_step6_20261017_155014/`): (a) gates off and (b) tuned
  (qwen similarity 0.56 / novelty 0.95, this run only) both pass every
  check incl. `fast_loop`; online == replay (36 trials each). Fast-loop
  time 3-16 ms per trial on the worker; `on_event` 0.7 us median;
  assistant latency 25.30 s off vs 25.52 s on (1 x 4, within noise).
  The missing-fact judge did not run (Known issue 24), and the usage
  labeler said "used" for every injected memory (Known issue 23), so the
  bins show where scores fall but not where usefulness changes. What
  they do show: profile candidates score 0.46-0.48 and task_context
  0.48-0.54, so the 0.56 similarity threshold dropped them on all 36
  trials. A single similarity threshold across memory types cannot keep
  them and filter conversations (0.50-0.64), which points to
  per-memory-type thresholds (open decision (e)).
- **Found and fixed on the way:** the retrieval event's `kept_ids` are
  taken after both retrieve gates, so redundancy drops were counted as
  similarity drops by the fast loop and attributed `retrieval_gate` by
  miss attribution (now `injection_gate`); the estimator intervals at
  0 of n / n of n excluded the observed rate; retrieval events never log
  the similarity threshold (Known issue 21, open).
- **Verification.** AIOS unit suite and Cerebrum `tests/agents` green
  (counts below); both goldens unchanged; smoke suite + probation pass
  on pm_v1 dev (below). Config restored to the baseline hash after every
  run; no kernel or scratch collection left.

## Subtask 15 outcome

- **Step 1.** Retrieval events log the applied similarity and
  redundancy thresholds (Known issue 21).
- **Step 2, usage labeler.** On pm_v1 the v1 labeler labeled 92-98% of
  same-user memories that were never injected as "used". Labeler v2
  scores memory-specific use (sentence margin over the user's other
  memories and the query; tokens only this memory has). Pooled
  leave-one-user-out balanced accuracy vs hard negatives (4 users, 3
  models, GPT-5.4 judge for positives): conversation 0.887, profile
  0.901, task_context 0.979 (v1 refit 0.742 / 0.638 / 0.937). Judge
  check by counterfactual: 34 / 50 agree; judged "used" confirmed 21 /
  24. Estimator noise rates = v2 FPR on hard negatives, FNR on
  judged-used (conversation and profile have fewer than 50 positives).
  `docs/USAGE_LABELER.md`.
- **Step 3, miss signal.** The Subtask-14 trials re-judged offline with
  pm_v1 decoys: decoy false-relevance 52.5% (next step 0.70, blocker
  0.63); miss weights updated. Dropped task contexts are missed (34 /
  34 drops, weighted rate 0.59), dropped conversations not. The miss
  bins now count each drop / reject once. `docs/MISS_ATTRIBUTION.md`.
- **Known issue 26.** Profiles and task contexts are injected with
  readable labels (KEY_ALIASES moved into the SDK, read by the kernel
  formatter).
- **Step 4.** Decision (g) grids re-derived per model and memory type
  (permissive static runs, 4 users x 12).
- **Step 5, re-search.** Session mode, 4 users x 6 per candidate, GPT-5.4
  judge, ~10 h. Winners: similarity 0.0 for all three models (every
  non-zero value loses 1.7-3.2 points); novelty qwen 0.99 / gpt-4o 1.01
  / llama 0.967 and redundancy qwen 0.889 / gpt-4o 0.771 / llama 1.01,
  mostly not distinguishable from neighbors. Confirmation runs (2 x 6):
  memories injected in 12 / 12 trials for every model.
  `docs/TUNED_BASELINE.md`.
- **Verification.** AIOS unit suite (now incl. `tests/modules/syscall`)
  754 passed, 24 skipped; Cerebrum `tests/agents` 380 passed, 2
  skipped, 6 xfailed; both goldens unchanged. Smoke + probation pass on
  pm_v1 dev: **OVERALL: PASS** (`logs/smoke/20261018_105022`). The first
  run (`20261018_103455`) failed only `probation_accounting`: the pass
  inherited the tuned qwen novelty 0.99, so nothing reached the band; it
  now pins novelty 0.6 (AIOS `b8187e2`). Config baseline hash (winners, labeler v2, pm_v1
  weights): `b499756713907e54d8dc02953aa1311b51220bf0aaef36d221241186f6e3f5e4`.

## Subtask 16 outcome

Steps 1-5 (per-memory-type static thresholds, headroom runs, batch-loop
framework and learner mode, closed-loop simulation tests, harness method
and smoke learner mode) are in `docs/BATCH_LOOP.md` and
`docs/HEADROOM.md`; the pilot (Step 6, gpt-4o) in `docs/BATCH_LOOP.md`
("Milestone pilot results"). **The qwen2.5:7b pilot is pending the
user's review of the gpt-4o results.**

- **Pilot (gpt-4o, 20 users x 12, pre-registered).** A 3.967, T 4.304,
  C 4.703, L1 / L2 / L3 4.219 / 4.207 / 4.271. L3 - T -0.033 [-0.117,
  +0.050]; L3 - C -0.432 [-0.526, -0.337]. Must: PASS (non-inferior to
  T; block tokens 1257 < 1263, a 0.5% difference). Target: FAIL (not
  within 0.25 of C); conversation similarity / novelty were raised
  (0.0 -> 0.46 / 1.01 -> 1.0) but drop nothing. All 30 learner changes
  were free moves; no guardrail decision, no rollback; exploration
  0.033. The learner was safe but learned nothing useful: the generic
  usage criterion cannot see the displacement harm (known issues
  29-31).

- **Headroom (Step 2).** Injecting only profile + task context raises
  the mean judge score by +0.76 (qwen) / +0.72 (gpt-4o) over gates-off,
  with 84-86% fewer injected tokens; not writing conversation memories
  costs nothing more. Cause: under gates-off the injector's 2000-token
  budget fills with the assistant's own conversation memories and drops
  profile / task context (Known issue to add at the close).
- **Verification after Step 5.** AIOS unit suite 789 passed, 24 skipped
  (both goldens unchanged); Cerebrum `tests/agents` 387 passed, 2
  skipped, 6 xfailed. Smoke + probation + learner on pm_v1 dev:
  **OVERALL: PASS** (`logs/smoke/20261018_181300`); the learner run made
  3 batches, 3 empty-range changes, 1 exploring trial of 6, history
  consistent with the batch events and equal to a replay.
- **Verification at the close (2026-10-20).** AIOS unit suite 796
  passed, 24 skipped (both goldens unchanged); Cerebrum `tests/agents`
  387 passed, 2 skipped, 6 xfailed. Smoke + probation + learner on
  pm_v1 dev: **OVERALL: PASS** (`logs/smoke/20261020_025853`). Config
  restored to the baseline hash below after every run; no kernel left;
  scratch collections dropped.
- **Config baseline hash** (adds `gate_learner.batch_loop`, off):
  `a43fb26516f7f535c2de549f42a6b13b28efcbd41c96d27cc766f8df9e9145d1`.

**Follow-up (cost-aware proposer, free-move batching, miss signal on,
cumulative anchor; 2026-10-20).** Details in `docs/BATCH_LOOP.md`
("Follow-up", "Acceptance rules, precisely", "Anchor study", "Second
pilot results").

- **Redesign.** `proposer: cost_aware` (default): tightenings that save
  tokens, ranked by estimated tokens saved per trial (>=
  `min_token_saving` 20), quality judged by the guardrail; a loosening
  must show a gain (one-sided 90% lower bound >= 0); per-direction
  cooldown with backoff; free moves similarity-only, one step below the
  data, all applied in one batch; no proposal without traffic
  (`min_traffic`). Budget cuts get their own fast-loop bin; the pilot
  and smoke learner runs run the missing-fact judge on every trial.
- **Cumulative anchor** (`anchor: true`, `anchor_update: fixed`,
  `anchor_epsilon: 0.35`): every change must also be non-inferior to a
  fixed window of trials under the starting settings (<= 160, frozen at
  the first guarded change). The only variant of the anchor study
  meeting all three adoption conditions (pm_v1 oracle in 18 / 20 seeds
  within 720 trials; pm_v2 worst seed -0.283; false rollbacks 0.135);
  `best_mean` (0.359) and `significant` (0.252) failed on false
  rollbacks, `fixed` with margin 0.25 on pm_v2 (-0.313).
- **Simulation (20 seeds, pm_v1 pattern).** Cost-aware reaches the
  oracle in 20 / 20 seeds (median 460 trials; generic 0 / 20); L - T
  +0.665, L - C -0.035; estimated vs realized tokens correlation 0.94.
- **Second pilot (gpt-4o, `s16pilot2`, same pre-registered criteria;
  A / T / C reused).** L1 / L2 / L3 4.307 / 4.594 / 4.299; L3 - T
  -0.006 [-0.135, +0.124]; L3 - C -0.404 [-0.510, -0.299]; L3 block
  tokens 194 (T 1263, C 204). Must: PASS (non-inferior; 85% fewer
  block tokens). Target: FAIL (not within 0.25 of C; conversation
  tightened: PASS). 7 guarded decisions (6 accepted, 1 rolled back),
  3 free moves. The rolled-back profile tightening (0.34 -> 0.54)
  removed the profile and cost -1.65 for 60 trials, the whole L3 - C
  gap: post-hoc (not pre-registered), outside that window L3 - C
  -0.013 [-0.083, +0.059], L3 - T +0.411 (known issue 34). The
  pre-registered verdicts stand as recorded; `s16pilot3` uses the same
  criteria, unchanged. **The qwen2.5:7b pilot remains pending the
  user's review.**
- **Verification at the follow-up close.** AIOS unit suite 838
  passed, 24 skipped (both goldens unchanged); Cerebrum `tests/agents`
  387 passed, 2 skipped, 6 xfailed (Cerebrum unchanged since
  `776d2a6`). Smoke (all five modes, learner with the missing-fact
  judge) + probation on pm_v1 dev: **OVERALL: PASS**
  (`logs/smoke/20261020_223313`); the learner run made 3 batches, 4
  changes, 0 rollbacks, 1 exploring trial, history equal to a replay.
  Config restored to the baseline hash below after every run; no
  kernel left; scratch collections dropped.
- **Config baseline hash** (adds the cost-aware keys and the anchor
  keys): `aaf12ad51c14a5c6bda78838333f94cd30f94b7da375a8cd3288473d5eabfb13`.
- **Follow-up 2 (removal guard + early stop; known issue 34).**
  `removal_guard: cost_benefit` (`removal_share` 0.5,
  `removal_min_saving` 150) and `early_stop_trials` 10 /
  `early_stop_margin` 1.0, chosen by a five-condition simulation study
  (the only passing variants: (a) cost-benefit alone and with (b);
  usage-only never reaches the pm_v1 oracle; early stop alone leaves
  the always-used trap at 0 / 20 seeds). Table in `docs/BATCH_LOOP.md`
  "Follow-up 2". New config baseline hash:
  `a004031e28c203d9fb1ce9cad56e04b63fcc4b3830d3bf93dcbb0c63937a384e`.
  The live run (`s16pilot3`, gpt-4o learner, same pre-registered
  criteria) awaits approval. Verification: AIOS unit suite 851 passed, 24
  skipped (goldens unchanged); Cerebrum `tests/agents` 387 passed, 2
  skipped, 6 xfailed; smoke + probation + learner with misses
  **OVERALL: PASS** (`logs/smoke/20261021_153754`); config at the hash
  above, no kernel left, scratch collections dropped.

**Guardrail defaults changed (review decision).** The batch-loop
guardrail defaults are now `guard_window` 40, `reference_window` 80,
`epsilon` 0.25 (`guard_level` 0.9), in the code
(`BatchLoopConfig`) and `config.yaml.example` (`config.yaml` synced
after the headroom run). Measured in the closed-loop simulator with
pm_v1-like reward noise (SD ~0.5), 50 seeds:

| Guardrail (level 0.9 unless noted) | False rollback (no-effect changes) | True loss 0.45 caught | True loss 0.2 caught |
|---|---|---|---|
| **40 vs 80 trials, epsilon 0.25 (defaults)** | **0.114** (325 decisions) | 1.000 | 0.805 |
| 20 vs 20, epsilon 0.15 (first defaults) | 0.668 (581) | 1.000 | 0.916 |
| 20 vs 20, epsilon 0.15, level 0.8 | 0.540 (630) | | |
| 20 vs 20, epsilon 0.3 | 0.299 (739) | | |
| 60 vs 100, epsilon 0.15, level 0.8 | 0.205 (195) | | |

Trade-off: a **0.25-point non-inferiority margin** (a change costing up
to ~0.25 of mean judge score can be accepted; 0.2 losses are caught 81%
rather than 92% of the time), and **about two batches per evaluated
change** (40 non-exploration trials under the change; the first
proposal, and the first after each verdict, waits for 80 trials under
the accepted settings). A 48-trial pm_v1 run per model cannot reach a
guardrail decision. `FalseRollbackTest` pins the defaults at or below
0.15 and the first defaults above 0.5. Two fixes the longer windows
needed: settings replaced by an accepted empty-range move stay in the
reference window, and a sparse range whose discounted evidence is below
`min_evidence` uses its raw counts.

## Tags (subtask → final commit)

Annotated tags, not pushed. Each AIOS tag is anchored on its subtask's
design/report doc (cited in the per-subtask detail above); the Cerebrum
tags mark the harness-side final commit for the subtasks that touched
that repo.

| tag | AIOS final commit | evidence doc | Cerebrum final commit |
|-----|-------------------|--------------|-----------------------|
| subtask-01 | `7d65fd3` | `GATE_LEARNER_INVESTIGATION_REPORT.md` | — |
| subtask-02 | `a75176e` | `GATE_ROUTING_VERIFICATION.md` | — |
| subtask-03 | `89469c7` | `MEM0_NATIVE_MODE.md` | — |
| subtask-04 | `0739a1a` | `WRITE_REQUEST_CONTEXT.md` | `2f74513` |
| subtask-05 | `ae74fdf` | `OLLAMA_CONTEXT_WINDOW.md` | — |
| subtask-06 | `9e42487` | `GATE_POLICY_INTERFACE.md` | — |
| subtask-07 | `9ee6341` | `LEARNER_STORE.md` | `1bb30ac` |
| subtask-08 | `fb3e009` | `EPISODE_LOG.md` | `1326c44` |
| subtask-09 | `302efd9` | this file (dev monitoring) | — |
| subtask-10 | `2525ebe` | `USAGE_LABELER.md` | — |
| subtask-11 | this subtask's final `docs:` commit (the `subtask-11` tag; follows `df7706e`, `bddb99a`, `7b5faf6`) | `MISS_ATTRIBUTION.md` | `a24c9ba` (`fix(judge):`) |
| subtask-12 | this subtask's final `docs(memory):` commit (the `subtask-12` tag; follows `28eefe8`, `c9a3e46`, `c0b9cbc`) | `WRITE_TIERS.md` | — (Cerebrum unchanged) |
| subtask-13 | the final `docs:` commit (follows `1dd7a01`) | `BENCHMARK_DATASET.md` | `ccabd00` |
| subtask-14 | the final `docs(learner):` commit (follows `274b2a3`, `1adf78e`, `62fae94`, `dd2eef0`, `ad5a002`) | `FAST_LOOP.md` | `d46e95e` |
| subtask-15 | the final `docs:` commit of Subtask 15 | `TUNED_BASELINE.md`, `USAGE_LABELER.md` | the Cerebrum `subtask-15` tag (after `9926ab7`) |
| subtask-16 | the final `docs:` commit of Subtask 16 | `BATCH_LOOP.md`, `HEADROOM.md` | the Cerebrum `subtask-16` tag (`776d2a6`) |

The AIOS `subtask-01…10` tags were re-pointed to the commits above per
the Subtask-11 follow-up tag table. Subtask 1 starts at `e23ec97`;
everything before it is pre-plan history (below). The Cerebrum tag
changes were applied as specified: `subtask-04 → 2f74513`,
`subtask-07 → 1bb30ac`, `subtask-08 → 1326c44`, and Cerebrum
`subtask-05` / `subtask-06` deleted.

## Pre-plan history (work before the subtask plan)

The self-improving-memory arc (subtasks 1–11) was preceded by a larger
body of foundational work on this branch and in Cerebrum, done before the
subtask numbering existed. **Everything before commit `e23ec97`
("docs(memory): add gate learner investigation report") is pre-plan
history** and is not part of any numbered subtask. `e23ec97` itself is
the first commit of Subtask 1 (tag `subtask-01` on `7d65fd3`). The
pre-plan work is intentionally NOT tagged.
Highlights, by theme:

- **Cross-agent shared memory + user-id scoping.** `_apply_sharing_filter`,
  per-user Mem0 collection routing, the `known_user_ids` registry, the
  `MemoryWriteBarrier`, and the injection-diagnostics plumbing
  (`.kiro/specs/cross-agent-shared-memory`, `mem0-user-id-scoping`,
  `memory-write-barrier`, `cross-agent-injection-bugs`).
- **Mem0 ChromaDB persistence** (`.kiro/specs/mem0-chromadb-persistence`)
  — shared `PersistentClient`, cross-restart persistence.
- **Natural-language memory formatting** (`MemoryFormatter`;
  `.kiro/specs/natural-language-memory-formatting`).
- **Judge v2 rubric + report drivers** (Cerebrum, pre-`e16400b`):
  decomposed `[0,5]` rubric, re-judge script, per-criterion breakdown on
  `JudgeScores`.
- **Accumulating-session synthetic data** (Cerebrum `45c0b3f` and the
  surrounding design docs) — the `generate_session` / `evolve_task_context`
  machinery the benchmark runs on.
- **Novelty-reward attribution and reject-reward variance.** Per-task-type
  novelty-gate bootstrap fail-open, novelty-reject reward with
  `task_type` provenance, equal-split credit, confidence-scaled reject
  reward + reject-update subsampling (`.kiro/specs/novelty-reward-attribution`,
  `.kiro/specs/reject-reward-variance`,
  `docs/TASK_CONTEXT_WRITE_PATH_TRACE.md`; tests such as
  `test_novelty_bootstrap_failopen.py`, AIOS `378c46e`).
- **Reward-attribution fixes.** Empty-retrieval credit (`28d282e`),
  one reward decision per arm per trial (`c295326`), in-place evolution
  under strict gates (`c2933f2`; Cerebrum `0b217a9` gate-bypassing upsert
  check).
- **The MANIFEST §S-numbered work.** Gate blindness, bootstrap traps,
  fail-open credit suppression, decisive-weighted novelty reward, and
  **gate/decision trace logging** (AIOS `851e6a2`, §S12–§S18c); dependency
  pins (`61fbfa6`; Cerebrum `e16400b`); trial_id plumbing and
  memory-count derivation (Cerebrum `6eef752`, `2acdec0`).
- **Injection diagnostics** on the response envelope (AIOS `fc7ff42`,
  Cerebrum `5022f62`; §S22).

These predate the plan and have their own spec docs under `.kiro/specs/`;
this section exists so the tag range (`subtask-01 …`) is not mistaken for
the start of all work on the branch.

## Verification

- **Smoke suite baseline:** `logs/smoke/20261017_165252/report.txt` —
  **OVERALL: PASS** (pm_v1 dev, Subtask 14, fast loop on in every mode;
  an earlier Subtask-14 run, `20261017_153327`, failed only native's
  `kernel_log_clean` on a Mem0 extraction parse error, Known issue 22).
  Subtask 13: `logs/smoke/20261015_155640/report.txt` —
  **OVERALL: PASS** (pm_v1 dev). All four modes (none/static/linucb/native) and the
  probation pass pass the
  per-mode checks: config-consistent, gating-status match, harness
  success, episode invariants, store-count cross-check (`logged==direct`
  for every user), kernel-log clean, no kernel leftover.
- **Unit suite (Subtask 15):** 754 passed, 24 skipped (incl.
  `tests/modules/syscall`). **Cerebrum `tests/agents` (Subtask 15):** 380
  passed, 2 skipped, 6 xfailed.
- **Unit suite (Subtask 14):** 722 passed, 24 skipped. **Cerebrum
  `tests/agents` (Subtask 14):** 371 passed, 2 skipped (opt-in online),
  6 xfailed (strict); `tests/test_live_kernel_guard.py` 5 passed.
- **Unit suite (Subtask 13):** 674 passed, 24 skipped.
- **Unit suite:** `tests/modules/memory/`,
  `tests/modules/llm/test_ollama_context_window.py`,
  `tests/environment/` green (with the 24 environment-gated skips noted
  above). Both golden equivalence tests
  (`test_gate_policy_golden_equivalence.py`,
  `test_injector_golden_equivalence.py`) unchanged and passing.
- The usage-labeler regression asserts the held-out test balanced
  accuracy 0.826 (±0.05) and proves an always-"used" labeler fails.
- The episode invariant checker is covered by
  `test_check_episodes.py` (a good log passes every mode; each invariant
  violation is caught individually).

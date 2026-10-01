# Self-Improving Memory — Development Status

Branch: `feature/self-improving-memory`. Each subtask lands as commits in
the repos it touches (AIOS kernel and/or the Cerebrum harness) and is
marked with an annotated git tag `subtask-NN` on its final commit.

This document is the single source of truth for where every subtask
stands, the open decisions, the known issues, and the standing rules.

## Standing rules

1. **Run the smoke suite at the end of every subtask** — the end-to-end
   gate-mode suite (`python scripts/e2e_smoke.py`), NOT the unit tests.
   See "Smoke suite" below.
2. **Every fix or feature includes a test that fails without it.**
3. **Update this file** (`docs/DEV_STATUS.md`) as part of the subtask.
4. **Tag each subtask** with an annotated `subtask-NN` tag on its final
   commit (do not push tags unless asked).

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

Latest baseline report: `logs/smoke/20261001_161834/report.txt` —
**OVERALL: PASS** (all four modes; every per-mode check green, incl. the
`store_count` cross-check `logged==direct` and the new
`no_kernel_leftover` check). (`logs/` is gitignored, so the report lives
only in the working tree; re-generate with `python scripts/e2e_smoke.py`.)

The kernel runs in its own process group; teardown SIGTERMs the group,
waits up to 10 seconds, SIGKILLs it, and `no_kernel_leftover` verifies
no kernel process from the run remains.

## Plan change (recorded at the start of Subtask 12)

A new **Subtask 13, "Fixed benchmark dataset and agent upsert fix"**, was
inserted into the plan. The plan is now **22 subtasks**; the former
Subtasks 13–21 are now **14–22**. Subtasks 1–12 keep their numbers and
tags. Forward references were renumbered accordingly (the memory-stats
merge/dedup pass, formerly Subtask 17, is now Subtask 18). Subtask 13
is expected to address Known issues 7 and 8 (non-reproducible synthetic data; profile
re-creation).

## Subtask progression

Eleven of the plan's 22 subtasks are done. Tags `subtask-01 … subtask-11` mark the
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

## Open decisions

| id | decision | disposition |
|----|----------|-------------|
| (a) | bandit disposition (keep LinUCB vs replace with the learner) | **open** |
| (b) | pin Mem0 2.0.0 | **done** |
| (c) | rewiring verification (gate routing / call sites) | **done** |
| (d) | δ (delta) initialization for the gate learner | **open** |
| (e) | static "all-mechanisms" variant | **reopened** — exact-duplicate profile writes make a dedup-aware baseline necessary (see Known issue 1) |
| (f) | baseline option (which baseline to compare against) | **chosen: option 3** |
| (g) | gate re-search grids | **resolved** — recorded in `docs/USAGE_LABELER.md` (and Subtask-10 outcome below) |
| (h) | extraction model (which model runs native Mem0 fact extraction) | **model-under-test recommended, awaiting confirmation** |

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
   but a fresh dev kernel inherits the leftover flags.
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
7. **Non-reproducible synthetic data.** Generated by the model-under-test
   at temperature 1.0 with **no fixed seed**, regenerated fresh every run
   (no disk cache; in-memory cache only under `--method all`). The same
   `--run-id` pins only the `user_id` suffix, not the generated content.
   See Known issue 8 and the Subtask-10 investigation.
8. **Profile re-creation.** The ProfileAgent writes a NEW profile memory
   every interaction instead of updating the existing one (distinct
   memory_id each time; identical content → novelty `max_sim = 1.0`).
   Cause still open — the gate-bypassing existence check returns no match
   at write time even though the record is stored and correctly typed.
   See the corrected duplicate-memory finding below.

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

- **Smoke suite baseline:** `logs/smoke/20261001_161834/report.txt` —
  **OVERALL: PASS**. All four modes (none/static/linucb/native) pass the
  per-mode checks: config-consistent, gating-status match, harness
  success, episode invariants, store-count cross-check (`logged==direct`
  for every user), kernel-log clean, no kernel leftover.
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

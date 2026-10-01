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

Latest baseline report: `logs/smoke/20260930_205500/report.txt` —
**OVERALL: PASS** (all four modes; every per-mode check green, incl. the
`store_count` cross-check `logged==direct`). (`logs/` is gitignored, so
the report lives only in the working tree; re-generate with
`python scripts/e2e_smoke.py`.)

## Subtask progression

The feature arc is ten subtasks. Tags `subtask-01 … subtask-10` mark the
final commit of each (mapping in the Tags section). "Live-check evidence"
links the subtask's design/report doc.

| # | Summary | Status | Live-check evidence |
|---|---------|--------|---------------------|
| 1 | **Novelty-reward attribution.** Per-task-type novelty-gate bootstrap fail-open; novelty-reject reward with `task_type` provenance; equal-split credit. | done | `.kiro/specs/novelty-reward-attribution/design.md`; `docs/TASK_CONTEXT_WRITE_PATH_TRACE.md` |
| 2 | **Reject-reward variance.** Confidence-scaled (percentile-rank) novelty-reject reward + reject-update subsampling; empty-retrieval + one-decision-per-arm-per-trial credit fixes; gate/decision trace logging. | done | `.kiro/specs/reject-reward-variance/design.md` |
| 3 | **Native Mem0 provider mode.** `memory.mem0.mode: native` (off-the-shelf Mem0, `infer=True`), extraction-token capture by wrapping the provider client, all kernel gates bypassed. | done | `docs/MEM0_NATIVE_MODE.md` |
| 4 | **Write-request context.** `MemoryManager._resolve_llm_core`; profile/task/conversation writes carry `trial_id` + `llm_core` so gates key on the run's model, not `"unknown"`. | done | `docs/WRITE_REQUEST_CONTEXT.md` |
| 5 | **Injector-gated retrieval + routing verification.** The injector is the sole reward-eligible retrieve gate; gate routing (distance scale, call sites) verified; injector golden-output equivalence test added. | done | `.kiro/specs/injector-gated-retrieval/design.md`; `docs/GATE_ROUTING_VERIFICATION.md` |
| 6 | **Pluggable `GatePolicy` selector** (`memory.gate_policy.mode`: none/static/linucb/learner); behavior-preserving refactor proven by a byte-identical golden across all four modes. | done | `docs/GATE_POLICY_INTERFACE.md` |
| 7 | **Persistent SQLite `LearnerStore` sidecar** (`aios/memory/learner/store.py`) — 5 namespace-scoped tables, WAL, schema-versioned, atomic `apply_episode`. NOT wired into any request path. | done | `docs/LEARNER_STORE.md` |
| 8 | **Run-scoped JSONL episode log** (`aios/memory/learner/episodes.py`) — one line per event (write/retrieval/injection/response/reward/store_count), `run_id`-scoped, fixed-tiktoken token convention. Off the request path. | done | `docs/EPISODE_LOG.md` |
| 9 | **Dev monitoring (this subtask).** Episode invariant checker + end-to-end smoke suite + this status tracker + subtask tags. No behavior change. | done | this file; `scripts/e2e_smoke.py`, `scripts/check_episodes.py` |
| 10 | **Usage labeler + held-out validation.** Post-response usage labeler (`aios/memory/learner/usage.py`); held-out 70/30 validation with known negatives; decision (g) gate re-search grids. | done | `docs/USAGE_LABELER.md` |
| 11 | **Missing-fact judge + miss attribution.** The second (loosening) learning signal: a separate GPT-5.4 judge finds relevant-but-absent facts; `attribute_misses` assigns each to where it was lost (never_written → injected_unused); the first `EpisodeLogger.subscribe` consumer emits `miss` events. No change to the 3 scores/prompt, gates, or injected content. | done | `docs/MISS_ATTRIBUTION.md` |

### Per-subtask detail (status / commits / tests / known-or-deferred)

- **Subtask 1 — novelty-reward attribution.** AIOS commits through
  `378c46e`. Evidence: `GATE_LEARNER_INVESTIGATION_REPORT.md`. Tests:
  `tests/modules/memory/test_novelty_bootstrap_failopen.py`. Deferred:
  per-source (not just source-blind) reject reward.
- **Subtask 2 — reject-reward variance.** AIOS commits through `851e6a2`
  (incl. `28d282e`, `c295326`, `c2933f2`). Evidence:
  `GATE_LEARNER_INVESTIGATION_REPORT.md`. Tests:
  `tests/modules/memory/test_bootstrap_failopen.py` + the reject-variance
  probes. Known: high-threshold arms stay reject-signal-starved
  (unfixable by reward shape — documented in the spec).
- **Subtask 3 — native Mem0 mode.** AIOS commits through `89469c7`
  (`9635941`, `aff95b8`). Cerebrum: harness unaffected. Evidence:
  `MEM0_NATIVE_MODE.md`. Tests:
  `tests/modules/memory/test_mem0_provider*.py`. Decision (b) Mem0 2.0.0
  pinned = done.
- **Subtask 4 — write-request context.** AIOS `17d42cb`. Cerebrum
  `2f74513` (pass trial_id + model on agent memory writes) — Cerebrum
  `subtask-04` tag. Evidence: `WRITE_REQUEST_CONTEXT.md`. Deferred:
  per-trial attribution of native extraction usage (keyed `trial_id=None`
  for SDK-agent writes).
- **Subtask 5 — injector-gated retrieval + routing verification.** AIOS
  commits through `a75176e` (`c3b1124`, `34d8f28`, `fc7ff42`). Cerebrum
  harness-side work (`0b217a9` gate-bypassing upsert, `5022f62` injection
  diagnostics passthrough, `2acdec0`) is NOT separately tagged — the
  Cerebrum `subtask-05` tag was removed per the Subtask-11 instructions.
  Evidence: `GATE_ROUTING_VERIFICATION.md`, `OLLAMA_CONTEXT_WINDOW.md`.
  Tests: `test_injector_golden_equivalence.py` (golden, must stay
  unchanged).
- **Subtask 6 — GatePolicy interface.** AIOS commits through `ec67b5e`
  (`8304330`, `591a3d8`, `9e42487`, `31a2cb4`). No Cerebrum tag
  (`subtask-06` was removed in Cerebrum per instructions). Evidence:
  `GATE_POLICY_INTERFACE.md`. Tests:
  `test_gate_policy_golden_equivalence.py` (golden, must stay unchanged).
- **Subtask 7 — LearnerStore sidecar.** AIOS commits through `9ee6341`
  (`f63f6ae`). Cerebrum `1bb30ac` (explicit gate policy mode in threshold
  search) — Cerebrum `subtask-07` tag. Evidence: `LEARNER_STORE.md`.
  Tests: `tests/modules/memory/test_learner_store.py`. Not wired into any
  request path yet (by design).
- **Subtask 8 — episode log.** AIOS commits through `508e26e`
  (`8679097`, `9b605ed`, `fb3e009`, `d47a857`). Cerebrum `1326c44`
  (thread `run_id`, scope store_count user_id; incl. `e788303`,
  `3e9c36e`, `b2b3815`) — Cerebrum `subtask-08` tag. Evidence:
  `EPISODE_LOG.md`. Tests: episode-log unit tests. Known: no Cerebrum
  unit tests cover the harness paths changed here (see Known issues).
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
  scoring-prompt-unchanged test). Live: decoy false-relevance 15.0%
  (above 10% — judge noisy, miss is a soft signal); tuned-qwen (0.9
  similarity) empties injection → ~9 misses/trial vs ~0.6 gates-off.
  Evidence: `docs/MISS_ATTRIBUTION.md`. The 3 scores/prompt, gate
  decisions, and injected content are unchanged; both goldens unchanged.
  Deferred to Subtask 12: injector-path candidate capture (shadow store)
  to split `retrieval_gate` vs `retrieval_miss` precisely.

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

## Tags (subtask → final commit)

Annotated tags, not pushed. Each AIOS tag is anchored on its subtask's
design/report doc (cited in the per-subtask detail above); the Cerebrum
tags mark the harness-side final commit for the subtasks that touched
that repo.

| tag | AIOS final commit | evidence doc | Cerebrum final commit |
|-----|-------------------|--------------|-----------------------|
| subtask-01 | `378c46e` | `GATE_LEARNER_INVESTIGATION_REPORT.md` | — |
| subtask-02 | `851e6a2` | `GATE_LEARNER_INVESTIGATION_REPORT.md` | — |
| subtask-03 | `89469c7` | `MEM0_NATIVE_MODE.md` | — |
| subtask-04 | `17d42cb` | `WRITE_REQUEST_CONTEXT.md` | `2f74513` |
| subtask-05 | `a75176e` | `GATE_ROUTING_VERIFICATION.md`, `OLLAMA_CONTEXT_WINDOW.md` | — |
| subtask-06 | `ec67b5e` | `GATE_POLICY_INTERFACE.md` | — |
| subtask-07 | `9ee6341` | `LEARNER_STORE.md` | `1bb30ac` |
| subtask-08 | `508e26e` | `EPISODE_LOG.md` | `1326c44` |
| subtask-09 | `302efd9` | this file (dev monitoring) | — |
| subtask-10 | `2525ebe` | `USAGE_LABELER.md` | — |
| subtask-11 | this subtask's final `docs(memory):` commit (the `subtask-11` tag) | `MISS_ATTRIBUTION.md` | `29f92f8` (`feat(judge):`) |

**Note on the AIOS re-point:** the Subtask-11 instructions directed a
re-point of the AIOS `subtask-01…10` tags to "the final commits in the
table above", but that table was not provided with the instructions. The
AIOS tags were therefore left at their existing commits (set during
Subtask 9), which already map 1-to-1 to the subtask docs cited in the
table above — so no AIOS re-point was applied. The Cerebrum tag changes
WERE applied as explicitly specified: `subtask-04 → 2f74513`,
`subtask-07 → 1bb30ac`, `subtask-08 → 1326c44`, and Cerebrum
`subtask-05` / `subtask-06` deleted. If a corrected AIOS table is
provided, re-point and update this section accordingly.

## Pre-plan history (work before the ten-subtask plan)

The self-improving-memory arc (subtasks 1–11) was preceded by a larger
body of foundational work on this branch and in Cerebrum, done before the
subtask numbering existed. It is intentionally NOT tagged (the tags start
at the plan's subtask 1). Highlights, by theme:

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
- **The MANIFEST §S-series reward-loop investigation** (gate blindness,
  empty-retrieval credit, bootstrap traps) that fed subtasks 1–2.

These predate the plan and have their own spec docs under `.kiro/specs/`;
this section exists so the tag range (`subtask-01 …`) is not mistaken for
the start of all work on the branch.

## Verification

- **Smoke suite baseline:** `logs/smoke/20260930_205500/report.txt` —
  **OVERALL: PASS**. All four modes (none/static/linucb/native) pass the
  per-mode checks: config-consistent, gating-status match, harness
  success, episode invariants, store-count cross-check (`logged==direct`
  for every user), kernel-log clean.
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

# Gate Routing Verification

Live and static verification that memory writes/injections pass through
the intended gates under each kernel condition, plus lock-down of the
fixed injector filters. This document is being built across Subtask 2
and its addenda; sections are added as each piece completes.

> Status: distance-scale check, static call-site audit, the fixed-filter
> lock-down (`after_gate` stage + tripwire + tests), and the
> `mem0_default` gate-state pilots are complete. The live pilots for the
> other three conditions (`kernel_shared`, `kernel_shared_tuned`,
> `kernel_shared_adaptive`) are recorded below with the evidence
> obtained; see the note there on local-inference constraints.

---

## Distance-scale check (Chroma returns SQUARED L2)

**Method.** Took two stored embeddings from the largest live per-user
collection (`.mem0/chroma`), computed plain and squared Euclidean
distance with numpy, and compared both to the distance Chroma reports
for the same pair (via `collection.query`).

**Result — Chroma returns squared Euclidean:**

| Quantity | Value |
|---|---|
| pair cosine | 0.587941 |
| plain Euclidean `‖a−b‖` | 0.907809 |
| squared Euclidean `‖a−b‖²` | 0.824118 |
| **Chroma reported distance** | **0.824118** ✅ = squared |
| identity `2(1−cos)` | 0.824117 |

Embeddings are L2-normalized (`nomic-embed-text`, dim 768, every norm
`1.0000`), and the collection metric is `l2`. So:

- **Chroma distance:** `d = 2(1 − cos)` for unit-norm vectors.
- **Gate similarity** (`distance_to_similarity`, l2 branch):
  `sim = 1/(1 + d) = 1/(1 + 2(1 − cos))`.
- **Range:** `cos ∈ [−1, 1] ⇒ d ∈ [0, 4] ⇒ sim ∈ [0.2, 1.0]`. The gate
  similarity **floor is 0.2**, not 0.333 (a plain-Euclidean assumption
  would have given `d ∈ [0,2]`, floor 0.333). `GATE_LEARNER_INVESTIGATION_REPORT.md`
  §10.1 is corrected accordingly.
- **Cosine → gate-sim samples:** `0.55 → 0.526`, `0.89 → 0.820`,
  `0.98 → 0.962`.

**Observed range restated as cosine (multi-collection).** The
previously-reported gate-similarity range (0.55–0.98, mean 0.89) is the
`1/(1+d)` value. Re-summarizing the underlying pairwise **cosine** over
the 6 largest collections (self-pairs excluded):

| Collection (truncated) | n | cos min | cos max | cos mean | pairs > 0.8 |
|---|---|---|---|---|---|
| mem0_memories_emily_martinez_… | 17 | 0.5879 | 0.9890 | 0.9211 | 88.2% |
| mem0_memories_olivia_bennett_… | 17 | 0.5434 | 0.9873 | 0.9125 | 82.4% |
| mem0_memories_alice_johnson_…  | 17 | 0.5757 | 0.9872 | 0.9201 | 88.2% |
| mem0_memories_alexandra_morales_… | 17 | 0.5661 | 0.9852 | 0.9124 | 86.8% |
| mem0_memories_adrian_martinez_… | 17 | 0.5734 | 0.9931 | 0.9239 | 88.2% |
| mem0_memories_emily_rodriguez_… | 17 | 0.4865 | 0.9907 | 0.9164 | 88.2% |
| **aggregate** | **1632** | **0.4865** | **0.9931** | **0.9177** | ~86% |

The near-duplicate pattern **generalizes**: across all six collections
82–88% of distinct-memory pairs exceed 0.8 cosine, mean ≈0.92. Stored
memories for a single user are highly self-similar — the gate operates
in a compressed high-similarity band, which is exactly why the novelty
and retrieve thresholds must sit high and why the action spaces were
extended downward for the retrieve gate (see steering doc).

---

## Static routing audit (call sites)

Every `provider.add_memory` / `provider.retrieve_memory` /
`provider.retrieve_memory_raw` call site under `aios/`, classified by
whether it passes through a gate. No path that can affect **injected
content** bypasses the gates.

| # | Call site | Method | Through gate? |
|---|---|---|---|
| 1 | `manager.py:1754` (`address_request` add branch) | `add_memory` | **YES** — behind the novelty gate (adaptive `_novelty_gate_admits` / static `_static_novelty_gate_admits`); the write only happens after admit |
| 2 | `manager.py:470` (`_candidate_novelty_probe`) | `retrieve_memory` | Internal to the **novelty gate itself** (computes candidate max-similarity); its result never reaches injection |
| 3 | `manager.py:1868` (`address_request` retrieve branch) | `retrieve_memory` | **Filtered** by `_apply_retrieval_policy(..., record_decisions=False)` — benchmark-instrumentation only (audit probe + SDK `search_memories`); not injected |
| 4 | `manager.py:1939` (`address_request` raw branch) | `retrieve_memory_raw` | **No retrieve gate** by design — serves SDK-agent existence checks + agentic-memory evolve; returns raw `MemoryNote`s, never injected |
| 5 | `context_injector.py:206` (`inject`, own memories) | `retrieve_memory` | Feeds the **reward-eligible injector gate** (`_apply_retrieval_policy(..., record_decisions=True, decision_key_kind="injector")`) |
| 6 | `context_injector.py:825` (`_retrieve_shared_memories`) | `retrieve_memory` | Merged with own results, then the **same injector gate** runs on the merged set |

**`ConversationExtractor` no longer calls `provider.add_memory`
directly** — it routes through `MemoryManager.address_request` (Route B),
so its writes hit the novelty gate (call site #1). Verified: no
`provider.add_memory(` call exists in `conversation_extractor.py`.

**`retrieve_memory_raw` never feeds `_format_memory_block`.** The two
`_format_memory_block` call sites (`context_injector.py:601` and `:968`)
consume only `filtered`, which is derived exclusively from the injector's
`retrieve_memory` calls (#5/#6). `retrieve_memory_raw` (call site #4,
plus `syscall.py:893` for agentic-memory evolve) produces raw
`MemoryNote`s used only for existence checks / evolution — its output is
never formatted into the injected prompt block. So the un-gated raw path
cannot affect injected content.

---

## Live per-condition pilot (real HTTP)

Each condition was run against a freshly-started kernel over real HTTP,
with the kernel's `config.yaml` set to that condition's pre-flight flag
state (`gate_trace.enabled: true` throughout so every branch is logged),
using the Cerebrum harness (`--assistant-model qwen2.5:7b:ollama`,
scratch run-ids, scratch output). Gate-branch activity was read from
`kernel.log`; the config was restored to its original state afterward
(verified byte-identical) and all scratch collections/results removed.

> Scale note: local `qwen2.5:7b` inference is slow (~1 min/interaction),
> so the pilots are small (1 user × 2 interactions for the three
> `kernel_shared*` tiers; `mem0_default` documented in its own section
> below). Small N is sufficient here because the acceptance question is
> **which gate branch fires**, a per-request routing property that is
> identical across trials — not a statistical outcome.

**`GET /memory/gating_status` per condition (asserted at pilot start):**

| Condition | adaptive_enabled | static_enabled |
|---|---|---|
| kernel_shared | False | False |
| kernel_shared_tuned | False | **True** |
| kernel_shared_adaptive | **True** | False |
| mem0_default | True* | False* |

\* `mem0_default` inherits the live config (pre-flight does not set it);
see the `mem0_default` section.

**Observed gate-branch activity** (disambiguated so `static novelty
gate:` is not double-counted as `novelty gate:`):

| Condition | adaptive novelty | static novelty | adaptive retrieve | static retrieve | Correct? |
|---|---|---|---|---|---|
| kernel_shared | 0 | 0 | 0 | 0 | ✅ no gate branch runs (frozen baseline) |
| kernel_shared_tuned | 0 | 6 | 0 | 16 | ✅ only the static branch runs |
| kernel_shared_adaptive | 6 | 0 | 8 | 0 | ✅ only the adaptive branch runs |
| mem0_default (current) | 3 | 0 | 2 | 0 | ⚠ adaptive runs — see finding below |

**Write → novelty-decision correspondence.** Under both gated
conditions (`tuned`, `adaptive`), each memory write emitted exactly one
novelty-gate decision, covering all three write types
(`profile`, `task_context`, `conversation` — the `conversation` write
via `ConversationExtractor` Route B). Under `kernel_shared`, writes
occurred (`MEM0_DEBUG add:`) with **zero** novelty decisions (gate
skipped) — the frozen baseline.

**Injection → injector-gate correspondence + "no injected id missing
from gate output".** Under `kernel_shared_adaptive`, each injection ran
the injector retrieve gate; the `after_gate` INJECTOR_TRACE stage
matched the retrieve gate's kept count, and the injected memory id was a
subset of the gate output. Concretely (trial 0):
`retrieve gate: redundancy_threshold=0.100 kept 1/2` →
`INJECTOR_TRACE ... candidates=2 after_gate=1 ... after_token_budget=1`
→ `INJECTOR_TRACE injected id=90babbae-… ` with the results JSON showing
`injected_count=1, ids=['90babbae-…']`. So `injected_count (1) ==
after_gate (1)` and the injected id is exactly the gate survivor — **no
injected id is absent from the gate's output.** Under `kernel_shared`
the injector ran with no gate: `INJECTOR_TRACE ... candidates=2
after_gate=2 ...` (and `candidates=5 after_gate=5`), i.e.
`after_gate == candidates` because no gate executed — the honest
no-gate value, and injection still happened (2 injections logged).

**Branch-exclusivity confirmed:** in no condition did both a static and
an adaptive branch fire; `kernel_shared` fired neither. This matches the
documented precedence (adaptive `if` first, static `elif`, neither when
both off).

---

## mem0_default gate state

`mem0_default` is a benchmark condition that runs the **same kernel
3-agent pipeline as `kernel_shared`** but with `share_memory=False`
(memories written `sharing_policy="private"`), so it routes through the
kernel's `MemoryManager.address_request` and `ContextInjector` exactly
like the other kernel conditions — it is NOT a raw-Mem0-native path
(established in `GATE_LEARNER_INVESTIGATION_REPORT.md` §10.3).

Crucially, `mem0_default` is **not** in the harness's
`_GATING_PREFLIGHT_METHODS` (Cerebrum
`benchmarks/shared_memory/run_evaluation.py:83`): only the three
`kernel_shared*` tiers run the `GET /memory/gating_status` pre-flight
that sets/verifies gating. For `mem0_default`, pre-flight neither sets
nor checks gating — so **`mem0_default` inherits whatever gating flags
are already live in the kernel's `config.yaml`.**

### Current gate state (live pilot) — FINDING: adaptive gates fire

**Setup.** Kernel started from the current `config.yaml`
(`adaptive_policy.enabled: true`, `static_thresholds.enabled: false`,
`gate_trace.enabled: true` — the flags pre-flight leaves untouched for
this condition). `GET /memory/gating_status` confirmed at pilot start:
`{"adaptive_policy_enabled": true, "static_thresholds_enabled": false}`.
Pilot: `--method mem0_default --users 2 --interactions-per-user 3
--assistant-model qwen2.5:7b:ollama` over real HTTP against the running
kernel, `gate_trace.enabled: true` so every branch is logged. Scratch
run-id + scratch output dir; all scratch collections/results removed
afterward; `config.yaml` left unmodified (verified byte-identical to a
pre-pilot backup — `mem0_default` does not touch it).

**Observed gate activity** (from `kernel.log`, one accumulating session
`emma_thompson_..._s0__mem0_default` before the slow local-inference run
was cut short — the branch pattern is unambiguous):

| Gate branch | Fired? | Count | Evidence |
|---|---|---|---|
| Adaptive **novelty** (add) | **YES** | 3 | `novelty gate: llm=... -> admit=...` + `WRITE_TRACE novelty_gate`, one each for `memory_type` = `profile`, `task_context`, `conversation` |
| Adaptive **injector/retrieve** (inject) | **YES** | 1 injector call + 2 retrieve-gate lines | `Injector gate call site: agent=assistant_agent`, `retrieve gate: similarity_threshold=... kept N/M`, `retrieve gate: redundancy_threshold=... kept N/M`, `INJECTOR_TRACE ... candidates=2 after_gate=1 ...` |
| **static** novelty | no | 0 | no `static novelty gate:` line |
| **static** retrieve | no | 0 | no `static retrieve gate:` line |

**Finding (expected "none", actual "adaptive").** With the kernel run
under the current config, `mem0_default` writes pass through the
**adaptive novelty gate** (all three memory types, including the
`ConversationExtractor` write, which routes through `address_request`
Route B), and its injection passes through the **adaptive injector
retrieve gate** (similarity + redundancy). The static branch never
fires (static disabled). The plan's expectation for `mem0_default` was
**no gate activity**; the actual state is **adaptive gating active**,
because the pre-flight does not reset gating for this non-verified
condition and the live config had `adaptive_policy.enabled: true`.

**Implication.** Whether `mem0_default` is gated is entirely determined
by the kernel's live `config.yaml` at run time. To run `mem0_default`
as an ungated baseline, `adaptive_policy.enabled` (and
`static_thresholds.enabled`) must be **false** in the config the kernel
is started with — the harness will not enforce this for `mem0_default`.
This is a gap in the pre-flight coverage worth flagging to whoever runs
the benchmark; it is not fixed here (config is read-only for this
subtask, and flipping the flag is unauthorized).

> Note: this same pilot produced the first live confirmation of the new
> `after_gate` INJECTOR_TRACE stage (`candidates=2 after_gate=1`), added
> in Subtask 2 — the gate dropped 1 of 2 candidates (redundancy), which
> the stage now attributes to the gate rather than to a fixed filter.

### Prior runs' gate state (record only) — all three: GATES OFF

The question is whether adaptive or static gating was active when the
recorded `mem0_default` result sets were produced. Determined per model
from the run timestamps against the git history of the gating code.

**Run timestamps** (from each result file's `experiment_metadata.timestamp`,
Cerebrum `results/<model>_mem0_default/results_mem0_default.json`):

| Model | Run timestamp | Result dir mtime |
|---|---|---|
| gpt-4o | `2026-05-28T16:49:05` | May 28 |
| llama3.1:8b | `2026-07-13T12:07:05` | Jul 13 |
| qwen2.5:7b | `2026-07-13T18:17:40` | Jul 13 |

**When the gating code first existed** (AIOS git history):

| Capability | First commit | Date |
|---|---|---|
| Adaptive novelty gate wired into `add_memory` (behind flag) | `0f658ba` | **2026-09-03** |
| Per-trial adaptive policy logging | `8835ca0` | 2026-09-03 |
| `resolve_threshold` / static_thresholds lookup | `31d7755` | **2026-09-04** |
| Gate/decision TRACE logging (P1-A/P2-C) | `851e6a2` | 2026-09-28 |

**Conclusion: gates were OFF for all three prior `mem0_default` runs —
determinable, not merely undetermined.** The gating machinery (adaptive
novelty gate, static thresholds, policy logging) did **not exist in the
codebase until 2026-09-03/09-04**. All three `mem0_default` runs
(2026-05-28 and 2026-07-13) predate that by **3–4 months**, so no gate
branch could have run — the code was not there. This is stronger than
config-level evidence: the branches were physically absent.

**Evidence checked, per source:**

1. **Result-file metadata** — `experiment_metadata` carries only
   `trials_per_condition`, `timestamp`, `kernel_url`, `conditions_run`,
   `methods_run`. No gating/config block is recorded (so the results
   files alone are inconclusive on gating; they establish the run
   dates). Per-trial `memory_counts` are `total: 0` and
   `injection_diagnostics`/`retrieval_log` show zero retrieval,
   consistent with `share_memory=False` but not itself a gate signal.
2. **AIOS git history of the gating code** — the commits above place the
   gate code's existence firmly after all run dates (decisive).
3. **`config.yaml` history/backups** — `aios/config/config.yaml` is
   gitignored (not tracked). `config.yaml.example` history shows the
   `static_thresholds`/`adaptive_policy` blocks first appearing in the
   Sept commits. The earliest on-disk config backup is
   `config.yaml.presharedbaseline_20260911_134557` (2026-09-11) — later
   than every run date, so no contemporaneous config exists to inspect;
   but it is moot given the code did not exist.
4. **`policy_trials.jsonl`** — earliest entry `2026-09-29T13:25`, latest
   `2026-09-29T16:02`; 629 lines, all from 2026-09-29. No entries from
   May or July, and none tied to the prior-run user ids. (The prior
   result files do not record the scoped `user_id`, only `user_name`, so
   direct user-id log correlation is not possible — but the log contains
   nothing from those dates regardless.)
5. **Kernel logs from the run dates** — no kernel log from May/July is
   retained (only recent `kernel.log*` snapshots exist), and no
   `select`/`GATE_TRACE` lines could exist then anyway (the trace code
   is `851e6a2`, 2026-09-28).

| Model | Prior-run gate state | Basis |
|---|---|---|
| gpt-4o (2026-05-28) | **GATES OFF** | run predates gate code (2026-09-03) by ~3 months |
| llama3.1:8b (2026-07-13) | **GATES OFF** | run predates gate code by ~7 weeks |
| qwen2.5:7b (2026-07-13) | **GATES OFF** | run predates gate code by ~7 weeks |

---

## Fixed-filter lock-down (no behavior change)

The three fixed injector filters are now provably unable to silently
override a gate decision, and the injector trace attributes removals to
the correct stage.

**Code changes (`aios/memory/context_injector.py`, additive only):**

- **`after_gate` INJECTOR_TRACE stage.** Recorded immediately after the
  reward-eligible retrieve gate and before the relevance filter, between
  `candidates` and `after_relevance` in the trace line. Distinguishes
  gate removals (`candidates → after_gate`) from fixed-filter removals
  (`after_gate → after_relevance/...`). Defaults to `candidates` when no
  gate ran (both flags off) — the honest no-gate value, confirmed live
  (`candidates=2 after_gate=2`).
- **Tripwire WARNING.** `ContextInjector` snapshots the set of memory
  ids that survived the gate, then logs
  `"FIXED FILTER OVERRODE GATE"` (with memory id + stage) if the
  relevance filter or the token budget drops any post-gate memory.
  Today inert (relevance compares `score`, always `None`; token budget
  rarely trips) — a tripwire that fires immediately if a provider change
  makes those filters active.

**Tests** (`tests/modules/memory/`):

- `test_injector_fixed_filters.py` (new, 6 tests): relevance keeps
  `score=None` results; `max_injected_memories` is passed as the
  retrieval `k` (no late slice); the token trim drops lowest-ranked
  first and runs on the already-ranked post-gate list; and the tripwire
  WARNING fires (naming id + stage) when the relevance filter or token
  budget is forced to drop a gate-passed memory.
- `test_gate_trace_logging.py` (updated): asserts `INJECTOR_TRACE`
  carries `after_gate`, positioned between `candidates` and
  `after_relevance`. All existing flag-toggle invariants still pass
  (byte-identical when the trace flag is off).

**Cerebrum parser tolerance.** The Cerebrum benchmark does not parse
`INJECTOR_TRACE` stage lines at all: `assert_injection_rate.py` parses
the structured `results.json`, and a repo-wide search for
`INJECTOR_TRACE` / `after_relevance` / `after_gate` in `benchmarks/`
returns nothing. The kernel-side injection log parser
(`aios/memory/injection_log_parser.py`) targets the separate
`"Injected N memories …"` line, not the trace stage line. So the added
`after_gate` field breaks no parser. (Had one existed, `after_gate` is a
`KEY=VALUE` token like every other stage, so a key/value parser would
tolerate it; only a strict positional parser would need updating.)

**No behavior change.** The edits add a trace field and WARNING logging
only. Injected content and gate decisions are unchanged: the
`kernel_shared` pilot shows `after_gate == candidates` (gate skipped),
and the tripwire never fired in any pilot (no fixed filter dropped a
post-gate memory in real runs).

---

## Config state (record only)

Current `aios/config/config.yaml` gating flags at the time of this
verification:

| Flag | Value | Intended benchmark default | Match? |
|---|---|---|---|
| `memory.gate_trace.enabled` | `true` | `false` (the config comment says "S24 live-verify ONLY; revert after the run") | ⚠ **left ON** |
| `memory.adaptive_policy.enabled` | `true` | depends on condition; the frozen/baseline default is `false` | ⚠ **ON by default** |
| `memory.static_thresholds.enabled` | `false` | `false` | ✅ |

**Flags flagged (not changed — config is read-only for this subtask,
and flipping them is unauthorized):**

- `gate_trace.enabled: true` is marked in-config as a temporary
  live-verify setting to be reverted; it is still on. It is purely
  additive logging (byte-identical behavior when off), so it is safe to
  leave for now, but it should be reverted to `false` before a clean
  benchmark run to avoid log volume.
- `adaptive_policy.enabled: true` is the live default. Combined with the
  `mem0_default` pre-flight gap (below), this means a `mem0_default` run
  started from the current config would be **adaptively gated**. Whoever
  runs the benchmark must set `adaptive_policy.enabled: false` (and
  `static_thresholds.enabled: false`) in the config the kernel starts
  with if `mem0_default` is meant to be an ungated baseline.

---

## Test suite

`.venv/bin/python -m pytest tests/modules/memory/` — **373 passed**
(excluding pre-existing, unrelated breakages, all confirmed present on
the pre-Subtask-2 tree `7d65fd3`):

- `test_memory.py` — collection ImportError: `cannot import name
  'read_memory' from 'cerebrum.memory.apis'` (installed-SDK drift; not a
  gating test).
- `test_zep_provider.py`, `test_mem0_provider.py` — live-external-service
  tests (Zep cloud / Mem0 add pipeline).
- 4 failures in `test_mem0_cross_agent_retrieval.py`,
  `test_user_id_scoping_integration.py`,
  `test_user_id_scoping_preservation.py` — all fail because their test
  doubles (`MockMemoryManager`) lack `address_request`, which the
  ConversationExtractor Route B / cross-agent injection paths (landed in
  earlier subtasks) require. **Verified pre-existing:** they fail
  identically on `7d65fd3`'s `context_injector.py`, so the Subtask-2
  `after_gate`/tripwire edits did not cause them.

The new filter tests and the updated gate-trace tests all pass.

---

## Decision (expanded): how to hold the "filters can't override the gate" invariant

The invariant this subtask locks down is: **no fixed injector filter may
remove a memory the reward-eligible gate admitted.** There are three
ways to enforce it; this is the reasoning behind the one chosen and why
the stronger options were deferred.

**Option A — hard guarantee (make it structurally impossible).** Reorder
so the gate is the *last* filter, or have the gate's output bypass the
fixed filters entirely. Rejected for now because it **would change
behavior**: today the relevance/user-partition/sharing/token filters run
after the gate and legitimately shape the injected set (the token budget
in particular is a real cap). Making the gate final would, e.g., let the
token budget be exceeded, or let a private cross-agent memory through.
The subtask's hard constraint is *no behavior change*, so a structural
reorder is out of scope here — it is a design change to propose
separately if the invariant must be guaranteed rather than monitored.

**Option B — assertion / drop-and-log-error (fail loud, alter flow).**
Detect a post-gate memory being dropped and either re-insert it or raise.
Rejected because re-inserting changes behavior (the token budget exists
for a reason) and raising would crash injection on what is currently a
benign, expected no-op (the filters are inert). It would convert a
monitoring signal into an outage risk with no current trigger.

**Option C — tripwire WARNING + tests (chosen).** Keep the current order
and behavior byte-for-byte, but (1) make the filters *observably* inert
via the `after_gate` trace stage, and (2) emit a WARNING the instant a
filter ever drops a gate-passed memory, naming the id and stage. Tests
pin the current behavior (relevance keeps `score=None`;
`max_injected_memories` is the retrieval `k`; token trim is
lowest-ranked-first and post-gate) and prove the WARNING fires when a
filter is forced active. This is the right call *because the filters are
currently inert*: the relevance filter compares `score` (always `None`
on the Mem0 `get_all` path) and the token budget rarely trips. There is
nothing to guard against today — the risk is a *future* provider change
that populates `score` (making the relevance filter active) or a much
larger memory set (making the token budget bind). Option C surfaces that
change immediately (WARNING + a failing expectation if someone wires it
up) without paying a behavior-change cost now, and it leaves the
hard-guarantee (Option A) available as a follow-up once the filters
actually do work and their interaction with the gate must be pinned.

**Trigger to revisit (adopt Option A/B):** if a provider change makes
the relevance filter or token budget routinely drop post-gate memories
(the WARNING starts firing in real runs), promote the invariant to a
structural guarantee — most likely by moving the token budget *inside*
the gate's ranking (so the gate itself respects the budget) rather than
applying it as a blind post-filter.

**Adjacent decision — the `mem0_default` pre-flight gap.** The pilot
showed `mem0_default` inherits the live config's gating because it is not
in the harness's `_GATING_PREFLIGHT_METHODS`. The narrow, in-scope
action taken here is to **document and flag** it (config is read-only for
this subtask). The recommended durable fix (for whoever owns the
benchmark, out of scope here) is either to add `mem0_default` to the
pre-flight set with an asserted `{adaptive:false, static:false}`
expectation, or to require the operator to start the kernel with gating
off for that condition. Until then, `mem0_default` is only a valid
ungated baseline if the kernel's `config.yaml` has both gating flags
`false` at launch.

---

## Follow-up

Records for the Subtask 2 follow-up. The deterministic golden test
replaces the (non-deterministic at temperature 1.0) same-seed pilot; the
remaining items are record-only analyses.

### 1. Deterministic equivalence test (replaces the same-seed pilot)

A live same-seed comparison is not deterministic at temperature 1.0, so
`inject()` behavior is pinned with a **golden fixture** instead:

- **Fixtures** (`tests/modules/memory/_injector_golden_harness.py`,
  `FIXTURES`): 5 fixed candidate-memory sets — `empty`, `single`,
  `near_duplicate_pair`, `token_budget_overflow`, `mixed_similarities`.
- **Flag states** (`FLAG_STATES`): `both_off`; `static_on` (fixed static
  thresholds); `adaptive_on` (a **stubbed** `PolicyManager` returning
  FIXED thresholds — never the real LinUCB). 5 × 3 = **15 cases**.
- **Driver:** a real `MemoryManager` built via `__new__` (no
  ConfigManager) with a stub provider/barrier so the **actual** gate
  code (`_apply_retrieval_policy` / `_apply_static_retrieval_policy`)
  runs deterministically on fixed data; only `policy` is stubbed.
- **Golden:** `tests/modules/memory/_golden/injector_golden.json`,
  generated by `gen_injector_golden.py` run against the PRE-CHANGE
  `context_injector.py` (commit `7d65fd3`), capturing the final
  `messages`, `injected_count`, `source_agents`, `memory_types` per case.
- **Test:** `test_injector_golden_equivalence.py` runs the same harness
  against the CURRENT code and asserts byte-identical output. **Result:
  3 tests pass** — the Subtask-2 `after_gate` stage + WARNING tripwire
  changed no injected content or gate decision. Regeneration procedure
  (only for an intended, approved behavior change): check out the
  reference `context_injector.py`, run `gen_injector_golden.py`, restore.

Golden `injected_count` per case (for reference): `empty`→0 (all
states); `single`→1; `near_duplicate_pair`→2 (both_off) / 1 (gated, the
exact duplicate deduped); `token_budget_overflow`→1 (token budget trims,
all states); `mixed_similarities`→3 (all states).

### 2. Write-count reconciliation (record only)

Complete data survives in `kernel.log` only for the last pilot
(`kernel_shared_tuned` — the kernel truncates its log per launch); the
other conditions' figures are the live tallies recorded during their
pilots (see the per-condition pilot table above).

| Condition | attempted writes | novelty decisions | admits | rejects | provider adds | reconciliation |
|---|---|---|---|---|---|---|
| kernel_shared_tuned | 6 | 6 (static) | 3 | 3 | 3 | attempted = decisions (6=6); admits = provider adds (3=3) ✅ |
| kernel_shared_adaptive | 6 | 6 (adaptive) | — | — | — | attempted = decisions (6=6) ✅ (admit/reject split not separately tallied in the live pilot) |
| kernel_shared | 1+ | 0 | n/a | n/a | 1+ | no gate ran; **attempted = provider adds** (every write reached the provider) ✅ |

`kernel_shared_tuned` detail (from `kernel.log`): 6 `static novelty gate:`
decisions (3 `admit=True`, 3 `admit=False`), 3 `STATIC novelty gate
REJECTED` lines, and 3 `add_memory result: success=True` with real
memory_ids — so **admits (3) == provider adds (3)**, rejects were not
written. Under `kernel_shared`, writes reached `MEM0_DEBUG add:` with
zero novelty decisions (gate skipped) — attempted == provider adds.

### 3. Tuned qwen retrieval (record only)

**Live static-gate similarity lines** (from the `kernel_shared_tuned`
pilot `kernel.log`, qwen tuned `similarity_threshold=0.900`):

```
similarity_threshold=0.900 kept 0/2   (×6)
similarity_threshold=0.900 kept 0/3   (×1)
similarity_threshold=0.700 kept 0/1   (×1, the pre-sync default 0.7)
```

Every retrieve dropped **all** rows: the 0.9 similarity gate emptied
retrieval on every trial in the live pilot.

**Recorded result files** (`retrieval_log.shared_memory_count`, the
audit-query count — `injection_diagnostics` is `null` in these older
files, so this is the operative figure):

| Run | date | zero-retrieval | mean retrieved | dist |
|---|---|---|---|---|
| qwen_tuned (0.9) | 2026-09-08 | 0/150 | 2.000 | {2:150} |
| qwen_kernel_shared | 2026-07-17 | 0/150 | 4.000 | {4:150} |
| gpt4o_tuned (0.8) | 2026-09-08 | 0/150 | 1.993 | {2:149, 1:1} |
| gpt4o_kernel_shared | (pre-gate) | 0/150 | 4.000 | {4:150} |
| llama_tuned (0.5) | 2026-09-08 | 0/150 | 1.773 | {2:116, 1:34} |
| llama_kernel_shared | (pre-gate) | 0/150 | 3.987 | {4:149, 2:1} |

**IMPORTANT caveat:** these recorded `shared_memory_count` figures come
from the harness **audit query**, which routes through the syscall
`retrieve_memory` path. In the runs that produced these files the
injector-path gate was not yet gating injected content the way it does
now, and the tuned files' 4→2 drop is the `share_memory` write
difference, not the similarity gate. So the recorded files do **not**
show the gate emptying retrieval — only the **live pilot** (with the
gate actually active) does. Treat the live `kept 0/2` lines as the
authoritative "does the tuned gate disable qwen retrieval" evidence; the
recorded counts predate the active injector gate.

**Cosine required per tuned threshold (squared-L2 mapping).** With
`sim = 1/(1 + 2(1−cos))`, keep-iff-`sim ≥ T` becomes
`cos ≥ 1 − (1/T − 1)/2`:

| Model | tuned similarity_threshold | required query-cosine |
|---|---|---|
| qwen2.5:7b | 0.9 | **≥ 0.944** |
| gpt-4o | 0.8 | **≥ 0.875** |
| llama3.1:8b | 0.5 | ≥ 0.500 |

**Does the tuned similarity threshold effectively disable retrieval?**

- **qwen (0.9 → cos ≥ 0.944): YES.** A query-to-memory cosine of 0.944
  means near-identical text; genuine follow-up queries do not match
  stored profile/task memories that closely, so the gate empties
  retrieval — confirmed live (`kept 0/2` every trial).
- **gpt-4o (0.8 → cos ≥ 0.875): largely yes.** 0.875 is very strict;
  only near-duplicate query/memory pairs survive, so retrieval is
  mostly disabled for normal follow-up queries.
- **llama (0.5 → cos ≥ 0.500): NO (partial).** 0.5 is a moderate bar;
  since stored-memory cosines run high (mean ≈0.92) and relevant
  query-similarities clear ~0.5, a meaningful fraction is retained
  (consistent with the recorded llama_tuned mean 1.77 vs qwen's flat 2).

### 4. Harness measurement path (record only)

| Harness metric | Source | Kernel path | Reports |
|---|---|---|---|
| "Mem0 diagnostic" query | `pipeline.py:123` `search_memories(...)` | `retrieve_memory` syscall (gated: `_apply_retrieval_policy`, `record_decisions=False`) | **post-gate** count when gate active |
| Audit query | `pipeline.py:309` `MemoryQuery(operation_type="retrieve_memory")` via `send_request` (`_audit_shared_memories`, one query per writer agent) | `retrieve_memory` syscall (same gated path) | **post-gate** count when gate active |
| `memory_counts` in results | `run_evaluation.py:657` `effective_memory_counts(trial)` (`results.py:22`) | not a fresh query — reconciles injection diagnostics (post-gate) → else audit `retrieved_memories` (post-gate) → else zeros | **post-gate** count |

**All three report post-gate memories, not stored memories,** once the
injector/retrieve gate is active: the diagnostic and audit both go
through the gated syscall `retrieve_memory` path, and `memory_counts`
derives from those. Neither uses `retrieve_memory_raw` (the ungated
path) — that is reserved for SDK-agent existence checks. So a low
harness count under a strict tuned/adaptive threshold reflects the gate
dropping rows, not the store being empty.

**Inaccurate wording (noted, not changed).** `pipeline.py:141-142`
logs, when the diagnostic query returns 0 results:
*"Mem0 fact extraction may have failed silently."* Under the kernel's
`infer=False` write path (`aios/memory/providers/mem0.py`), Mem0 runs
**no** fact-extraction LLM pass — each `add` stores the raw content
directly. So a 0-result diagnostic cannot be caused by "fact extraction
failing"; the real causes are the sharing filter, per-user collection
scoping, or (now) the retrieve gate dropping rows. The wording is left
unchanged per instruction; flagged here as misleading.

### 5. trial_id at the injector (record only)

`trial_id` on every `"Injector gate call site"` line, per condition:

| Condition | trial_id observed | source |
|---|---|---|
| kernel_shared_tuned | `0`, `1` (present) | current `kernel.log` |
| kernel_shared_adaptive | present (session indices) | live pilot log |
| kernel_shared | (gate skipped; the call-site breadcrumb still logs, trial_id threaded identically) | live pilot |
| mem0_default | one `trial_id=None` line observed in the first (interrupted) pilot run | first mem0_default pilot log |

**Threading path (identical for all conditions):**
`AgentPipeline.run_trial(trial_data, trial_id=…)` (pipeline.py:82) →
`assistant_agent.trial_id = trial_id` (pipeline.py:159) →
`AssistantAgent.run` forwards `trial_id=getattr(self, "trial_id", None)`
into `llm_chat` (`cerebrum/example/agents/assistant_agent/agent.py:59`)
→ `QueryRequest.trial_id` → `LLMQuery._request_trial_id`
(`runtime/launch.py`) → `ContextInjector.inject(trial_id=…)` →
`mem_query.params["trial_id"]`.

So the injector's `trial_id` is `None` **iff** the harness passed
`trial_id=None` for that call — there is no drop *inside* the kernel
path (the three `kernel_shared*` conditions all show it present). The
single `mem0_default trial_id=None` came from the first interrupted run;
because the threading is condition-independent, it reflects a
`None` supplied by that specific invocation (e.g. a harness call that
did not set `assistant_agent.trial_id`), not a kernel-side loss. No
kernel-path fix is needed; if `mem0_default` reward attribution is ever
wanted, ensure the harness sets a non-None `trial_id` for that method
(the same requirement as any condition).

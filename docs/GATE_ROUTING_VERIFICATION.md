# Gate Routing Verification

Live and static verification that memory writes/injections pass through
the intended gates under each kernel condition, plus lock-down of the
fixed injector filters. This document is being built across Subtask 2
and its addenda; sections are added as each piece completes.

> Status: the `mem0_default` gate-state section below is complete
> (Subtask 2 addendum). The broader per-condition pilot table, call-site
> table, and distance-scale section land with the main Subtask 2 report.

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

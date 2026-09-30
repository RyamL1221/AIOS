# Pluggable GatePolicy Interface

**Subtask 6.** The three memory gates — **novelty** (on write),
**similarity** and **redundancy** (on retrieve) — used to be implemented
as scattered `if adaptive / elif static` branch pairs inside
`MemoryManager` and `ContextInjector`, with all the LinUCB credit rules
(equal-split, P2-C, P1-A V3, reject reward + subsampling, bootstrap
fail-opens, reward normalization) inlined in the manager. This refactor
replaces that with a single `GatePolicy` interface selected by ONE config
setting, `memory.gate_policy.mode`. The call sites are now
policy-agnostic; a new policy drops in without touching the manager.

**This is a pure, behavior-preserving refactor.** Gate decisions, kept
ids, LinUCB `A`/`b` state + per-arm update counts, and
`policy_trials.jsonl` records (apart from `ts`/`run_id`) are byte-identical
in every mode. The one intentional behavior change is a
misconfiguration guard — see §7.

## 1. The interface (`aios/memory/gating/`)

- **`GateContext`** (`types.py`) — the input to a decision: `gate`
  (`novelty` / `similarity` / `redundancy`), resolved `llm_core`,
  `task_type`, `memory_type`, `user_id`, `trial_id`, `decision_key_kind`
  (`syscall` / `injector`), an optional `candidates` list
  (`GateCandidate{id, score, timestamp}`) for list-aware policies, and —
  on the write path — the novelty probe signals `max_sim` / `has_type`.
- **`GateDecision`** (`types.py`) — the output: a `threshold` OR an
  explicit `keep_ids` (see §2), a policy-private `handle` (opaque to the
  call site; carries the LinUCB decision tuple), a `decision_id` (the
  reward-ledger key the call site stamps), and the flags `decisive` /
  `forced` / `fail_open` / `counterfactual`.
- **`GatePolicy`** (`base.py`) — the ABC. Class attributes: `mode`,
  `gates_enabled` (False ONLY for `NonePolicy` → call sites skip the gate
  entirely, giving the byte-identical frozen baseline), `records_rewards`
  (True only for LinUCB). Methods:
  - `decide(ctx) -> GateDecision`
  - `on_write_outcome(decision, admitted, max_sim)` — inline write-time
    reward (the LinUCB reject reward); no-op for none/static.
  - `update(decisions, reward, trial_meta) -> int` — credit a trial's
    reward across recorded decisions; no-op returning 0 for none/static.
  - `bootstrap_ready(decision) -> bool` — is the decision's arm
    trustworthy yet? (drives the retrieve total-wipeout fail-open);
    always True for none/static (no bootstrap window).
  - `status() -> dict` — JSON snapshot for `/memory/gating_status`.

  The interface is deliberately minimal — exactly the methods the four
  implementations need, no more.

## 2. Why `keep_ids` exists (the forward-looking plug point)

Today's three policies each return a single scalar `threshold`, and the
call site applies the existing per-gate comparison helper
(`_novelty_admits`, `_filter_by_similarity`, `_dedupe_by_redundancy`).
But later subtasks add policies that decide over the WHOLE candidate list
at once — a relative cutoff, per-memory priors, learned redundancy — and
cannot express their decision as one threshold.

`GateDecision.keep_ids` is the seam for that: when a policy sets it, the
call site keeps EXACTLY those candidate ids and skips the threshold
comparison. `GateContext.candidates` feeds the list in. Neither is used
by the current three policies (they leave `keep_ids=None`), but building
them into the interface now means the list-aware policies plug in
**without another refactor** of the call sites. A test-only
`_KeepIdsPolicy` in `test_gate_policy_interface.py` exercises the
`keep_ids` path end-to-end.

## 3. The four implementations

| Mode | Class | `gates_enabled` | `records_rewards` | Notes |
|------|-------|-----------------|-------------------|-------|
| `none` | `NonePolicy` | **False** | False | No gating (frozen baseline). Call sites skip the gate entirely. |
| `static` | `StaticPolicy` | True | False | Fixed thresholds via `static_thresholds.resolve_threshold`. Disjoint from any reward loop. |
| `linucb` | `LinUCBPolicy` | True | True | Wraps the existing `PolicyManager`/`LinUCBBandit` (internals unchanged). Owns ALL credit rules. |
| `learner` | — | — | — | Reserved. `build_gate_policy` raises "not implemented yet" until a later subtask. |

`aios/memory/policy.py` (`PolicyManager`, `LinUCBBandit`,
`JUDGE_MAX_SCORE`, `build_context_vector`) is unchanged and remains
importable — `LinUCBPolicy` wraps it.

## 4. Where each LinUCB credit rule now lives

All of these moved OUT of `MemoryManager` and INTO `LinUCBPolicy`
(`aios/memory/gating/linucb_policy.py`), byte-for-byte preserved:

| Rule | Old location (manager.py) | New location (LinUCBPolicy) |
|------|---------------------------|-----------------------------|
| Threshold selection + novelty select-event log | `_novelty_gate_admits` | `decide` → `_decide_novelty` |
| Per-type novelty bootstrap fail-open + `forced`/`decisive` | `_novelty_gate_admits` | `_decide_novelty` |
| Retrieve select-event logging | `_apply_retrieval_policy` | `log_retrieve_select` |
| Per-arm total-wipeout readiness | inline `arm_update_count < BOOTSTRAP_MIN_UPDATES` | `bootstrap_ready` |
| Kept-wipeout counterfactual marking | inline 5th-tuple `True` | `mark_counterfactual` |
| Inline reject reward (confidence-scaled percentile + subsampling + P2-C zero) | `_reward_novelty_reject` / `_confidence_scaled_reject_reward` | `on_write_outcome` → `_reward_novelty_reject` / `_confidence_scaled_reject_reward` |
| Equal-split + P2-C novelty zeroing + P1-A V3 counterfactual zeroing + reward-event log | `report_reward` Pass 2 | `update` |
| Reward normalization (`/ JUDGE_MAX_SCORE`) | `PolicyManager.update` | unchanged (still `PolicyManager.update`) |
| Constants (`BOOTSTRAP_MIN_UPDATES`, `RANK_MIN_SAMPLES`, `REJECT_HISTORY_CAP`, `REJECT_REWARD_LO/HI`) | `MemoryManager` class attrs | `LinUCBPolicy` class attrs |

**What stays in the manager** (shared, gate-agnostic): the provider
similarity probe (`_candidate_novelty_probe`), the comparison helpers
(`_novelty_admits`, `_filter_by_similarity`, `_dedupe_by_redundancy`),
the reward-ledger collection/pop in `report_reward`, and the fail-open
orchestration in `_apply_retrieval_policy` (which now calls
`gate_policy.bootstrap_ready` / `mark_counterfactual` rather than reading
bandit state directly). The manager stamps each recorded
`GateDecision.decision_id` with the ledger key, and `LinUCBPolicy.update`
logs the reward event with that key — so `policy_trials.jsonl` records
stay byte-identical.

## 5. Reward ledger

`MemoryManager._pending_reward_decisions` now maps a ledger key
(memory_id, or a synthetic `__empty__{tid}` / `__injector__{tid}` key) to
a list of **`GateDecision` objects** (previously raw tuples; the old tuple
is now inside `GateDecision.handle`). `report_reward` collects the
decisions for a trial (memory-keyed + `__empty__` + `__injector__`),
pops them (consume-once, unchanged), and delegates the credit math to
`gate_policy.update(collected, reward, trial_meta)`. None/static policies
record nothing (`records_rewards=False`), so their ledger stays empty and
`report_reward` is a fast no-op.

## 6. Config migration

New setting (kept in sync between `config.yaml` and `config.yaml.example`):

```yaml
memory:
  gate_policy:
    mode: "none" | "static" | "linucb" | "learner"
```

When `mode` is **absent**, it is derived from the legacy flags for
backward compatibility:

| `adaptive_policy.enabled` | `static_thresholds.enabled` | derived mode |
|---------------------------|-----------------------------|--------------|
| false | false | `none` |
| false | true | `static` |
| true | false | `linucb` |
| **true** | **true** | **startup error** (see §7) |

An explicit `mode` always wins over the legacy flags. `learner` fails at
startup with "not implemented yet". Native Mem0 mode forces `NonePolicy`
regardless of configuration (keeping the Subtask-3 gate bypass + startup
WARNING). Selection lives in `aios/memory/gating/factory.py`
(`derive_mode`, `build_gate_policy`); `MemoryManager.__init__` calls it.

## 7. The one intentional behavior change

Previously, if BOTH `adaptive_policy.enabled` and
`static_thresholds.enabled` were true, the manager SILENTLY let the
adaptive path win (a precedence flagged as unenforced in Subtask 1). Now,
if both legacy flags are on and no explicit `gate_policy.mode` is set,
the kernel **fails at startup** with a clear message telling the operator
to set `gate_policy.mode` explicitly. This is the only behavior change in
the refactor, and it only affects a misconfiguration — no valid single-
mode configuration is affected.

## 8. Equivalence evidence

- **Golden fixture** (`tests/modules/memory/_golden/gate_policy_golden.json`),
  captured from the PRE-REFACTOR commit by
  `gen_gate_policy_golden.py`, records per-step gate decisions + kept
  ids, the LinUCB `A`/`b` matrices + per-arm update counts, and every
  `policy_trials.jsonl` record (ts/run_id normalized), across all four
  modes (`both_off`, `static_on`, `adaptive_on`, `native`).
  `test_gate_policy_golden_equivalence.py` replays the same harness on
  the refactored code and asserts a byte-identical match — **it passes.**
- **Injector golden** (`test_injector_golden_equivalence.py`) passes
  unchanged (3/3).
- **Full required suite** (memory + LLM context-window + environment):
  **434 passed, 24 skipped, 0 failed** — no new ignores. Includes 15 new
  interface tests (`test_gate_policy_interface.py`) covering mode
  derivation, the both-flags startup failure, learner-not-implemented,
  native forcing NonePolicy, and `keep_ids` honored by a call site.
- **Live check** (qwen, 1 user × 2 interactions) confirmed all three
  modes end-to-end against a running kernel: `none`/`kernel_shared`,
  `static`/`kernel_shared_tuned`, `linucb`/`kernel_shared_adaptive`. The
  Cerebrum harness pre-flight passed for all three **without any
  Cerebrum change** (the `/memory/gating_status` legacy fields are
  derived from the mode), and the expected gate log lines appeared per
  mode (none: no gate-decision lines; static: static-threshold lines
  only; linucb: adaptive gate + `report_reward` reward loop).

## 9. Status endpoint

`GET /memory/gating_status` keeps its existing fields
(`adaptive_policy_enabled`, `static_thresholds_enabled`,
`static_thresholds_config`) — now DERIVED from the effective mode so
Cerebrum's pre-flight keeps working unchanged — and ADDS `policy_mode`
and `policy_status` (the policy's own `status()` output: bandit update
counts for linucb, the static config for static, just the mode for none).

## 10. Files

- `aios/memory/gating/{__init__,types,base,none_policy,static_policy,linucb_policy,factory}.py` — the new package.
- `aios/memory/manager.py` — rewired: `_gates_active()` replaces
  `_adaptive_gate_active`/`_static_gate_active`; `_novelty_gate_admits`
  and `_apply_retrieval_policy` delegate to `gate_policy`; the
  static/reject/reward-credit methods were removed (moved into
  `LinUCBPolicy`); `report_reward` delegates to `gate_policy.update`.
- `aios/memory/context_injector.py` — the injector gate call uses
  `mm._gates_active()` + the unified `_apply_retrieval_policy`.
- `runtime/launch.py` — `/memory/gating_status` (§9).
- `aios/config/config.yaml` + `config.yaml.example` — `gate_policy.mode`.

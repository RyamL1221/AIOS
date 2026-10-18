# Gate-Learner Sidecar Store (Subtask 7)

`LearnerStore` (`aios/memory/learner/store.py`) is a persistent
SQLite-backed sidecar that holds everything the future gate learner
learns. It lives OUTSIDE Mem0 — its own file under `.aios_state/` — and
survives kernel restarts.

**Not wired in yet.** As of Subtask 7 nothing in a request path reads
from or writes to the store. Constructing it and calling its methods has
no effect on gate behavior. The two golden equivalence tests
(`test_gate_policy_golden_equivalence.py`,
`test_injector_golden_equivalence.py`) are unchanged and pass. Later
subtasks connect the store to the live gates.

**Update (Subtask 12): schema v2, and the kernel now opens the store.**
`SCHEMA_VERSION` is 2. v2 adds the `shadow_memories` table (rejected
writes and expired probation memories) and four `memory_stats` columns
(`tier`, `user_id`, `idle_trials`, `probation_payload`) for the probation
lifecycle; a v1 file is upgraded in place by `_migrate`, keeping its
rows. `register_write_tiers` opens the store at kernel startup and an
episode-log subscriber writes to it, off the request path. Still nothing
in the store feeds a gate decision. See `docs/WRITE_TIERS.md`.

## Configuration

```yaml
memory:
  gate_learner:
    sidecar_path: ".aios_state/gate_learner.sqlite"  # SQLite file
    namespace: "default"                             # default row scope
```

- `sidecar_path` — the SQLite file. Its parent directory (`.aios_state/`)
  is gitignored and created lazily on first open.
- `namespace` — the default namespace for store operations (see below).

Both keys live in `aios/config/config.yaml` and
`aios/config/config.yaml.example` (kept in sync per the config-sync
rule). All settings have code defaults, so omitting the block is safe.

## Namespace semantics

Every row in every table is scoped by a `namespace` string, part of each
table's primary key. This lets multiple experiments (or multiple models,
or a scratch run vs. a real run) share ONE store file without
cross-contamination — reads, increments, `apply_episode`, and
`reset_namespace` all operate within a single namespace. The constructor
takes a default namespace; every method accepts `namespace=...` to target
a different one. `list_namespaces()` returns every namespace that has at
least one row anywhere.

## Schema

SQLite in WAL mode. A `schema_version` table stores a single integer
(`SCHEMA_VERSION`, currently **1**). On open: a fresh file is stamped
with the current version; a file whose stored version is **newer** than
the code raises `SchemaVersionError` (loud, not a silent misread); an
**older** version routes through `_migrate` (a hook — no migrations exist
at v1). Five data tables, one per learner concern:

| Table | Primary key | Fields | Why it exists / who uses it |
|-------|-------------|--------|------------------------------|
| `memory_stats` | `(namespace, memory_id)` | `llm_core`, `fact_type`, `memory_type`, `written_trial_id`, counters `retrieved` / `injected` / `used` / `missing_piece`, `created_at`, `last_used_at`, `hot` | Per-memory lifecycle counters. Feeds the learner's per-memory value estimate; `merge_memory_stats` supports the Subtask-19 memory dedup/merge pass. |
| `fact_type_stats` | `(namespace, llm_core, fact_type)` | counters `written` / `used` / `missed_due_to_reject`, `tau` (nullable) | Per-(model, fact-type) aggregates plus the current learned threshold `tau`. Drives per-fact-type threshold learning (the write-gate learner). |
| `pair_stats` | `(namespace, llm_core, sim_bin)` | `pairs_co_injected`, `second_also_used` | Redundancy co-injection counts, binned by MiniLM cosine similarity in `SIM_BIN_WIDTH = 0.02` bins (`sim_bin(0.734) == 36`). Drives the redundancy gate's learned curve. |
| `skip_dataset` | `(namespace, trial_id)` | `llm_core`, `features` (JSON), `label`, `created_at` | One training row per trial: feature vector + label (was any retrieved memory used). Training set for the retrieval-skip model. |
| `gate_params` | `(namespace, snapshot_id)` | `llm_core`, `params` (JSON), `batch_index`, `known_good`, `guardrail_result` (JSON), `created_at` | Versioned parameter snapshots for rollback. `latest_known_good_snapshot()` selects the newest `known_good=1` snapshot to roll back to after a bad batch. |

JSON columns (`features`, `params`, `guardrail_result`) are serialized in
the store and deserialized into plain dicts on read.

## Concurrency

**Single shared `sqlite3` connection (`check_same_thread=False`) guarded
by a re-entrant `threading.RLock`, database in WAL mode.**

The store is reached from multiple threads: request-handling syscall
threads, the scheduler thread, and the `ConversationExtractor` daemon
thread. Every public method holds the lock for its entire body, so:

- all writes serialize — one writer at a time, no lost updates (verified:
  8 threads × 500 increments each yields exactly 4000);
- `apply_episode` is genuinely all-or-nothing — its whole batch runs in
  one transaction under one lock hold, committing once at the end and
  rolling back entirely on any error.

WAL mode lets an external reader (e.g. `scripts/learner_store.py`) open
the same file without blocking the writer.

**Why not per-thread connections?** They were considered and rejected:
coordinating `apply_episode`'s single-transaction atomicity across
independent per-thread connections is materially harder to reason about
and prove correct. One connection + one lock is the simplest arrangement
that is obviously correct, and the store's write volume (per-trial
episodes) does not need connection-level parallelism.

## API

All SQL lives inside `store.py`; callers use typed methods and receive
dataclasses (`MemoryStat`, `FactTypeStat`, `PairStat`, `SkipRow`,
`GateParamSnapshot`) or plain dicts. No SQL leaks past the module.

**Reads:** `get_memory_stats(memory_id)`,
`get_memory_stats_batch(memory_ids)` (chunked under SQLite's variable
limit), `get_fact_type_stats(llm_core, fact_type)`,
`get_pair_stats(llm_core, sim_bin)`, `iter_skip_dataset()` (materialized
under the lock, then yielded), `latest_snapshot()`,
`latest_known_good_snapshot()`.

**Increments (upsert-and-add, row created if absent):**
`increment_memory_stats(...)`, `increment_fact_type_stats(...)`,
`increment_pair_stats(...)`, plus `set_fact_type_tau(...)` and
`set_memory_hot(...)` for the non-counter fields.

**Appends (`INSERT OR REPLACE`, idempotent per key):**
`append_skip_row(trial_id, ...)`, `append_snapshot(snapshot_id, ...)`.

**Maintenance:** `merge_memory_stats(source_ids, dest_id)` — sums the
four counters across all involved rows into `dest_id`, keeps the
**earliest** `created_at` and the **latest** `last_used_at`, ORs `hot`,
preserves `dest`'s static fields (creating `dest` from a source's fields
if it did not exist), and deletes the source rows — all in one
transaction. `delete_memory_stats(ids)`, `reset_namespace(namespace)`,
`list_namespaces()`, `namespace_summary(namespace)`.

**Atomic episode:** `apply_episode(delta)` applies one trial's
`EpisodeDelta` (memory / fact-type / pair increments + optional
row-creation metadata + `last_used_at` stamps) in a single transaction.

The single-shot increment/append methods each commit immediately; the
internal `_increment_*_locked` helpers do NOT commit, so `apply_episode`
can compose many of them under one transaction boundary.

## Inspection tool

`scripts/learner_store.py` is a read/maintenance CLI over the store. It
resolves the file from `memory.gate_learner.sidecar_path` (or `--path`)
and never mutates counters — the only write action is a
confirmation-gated namespace reset.

```bash
python scripts/learner_store.py list
python scripts/learner_store.py summarize --namespace default
python scripts/learner_store.py reset --namespace exp1 --confirm
```

- `list` — every namespace present in the file.
- `summarize` — per-table row counts + the latest snapshot for a
  namespace (default from config).
- `reset` — deletes ALL rows for one namespace; **refuses to run without
  `--confirm`** (exits non-zero with an explanation), and reports the
  per-table before→after counts when it does run.

## Tests

`tests/modules/memory/test_learner_store.py` (17 tests, run standalone
with `.venv/bin/python tests/modules/memory/test_learner_store.py` or via
pytest). Coverage: create + reopen persistence, namespace isolation,
every read + write method, `apply_episode` applies-all and rollback
(exception mid-transaction leaves the store exactly as before), concurrent
increments from 8 threads summing to exact totals, `merge_memory_stats`
semantics (including creating `dest` from a source), latest-known-good
snapshot selection, and schema-version-mismatch detection (error names
both versions). The full required suite
(`tests/modules/memory/ tests/modules/llm/test_ollama_context_window.py
tests/environment/`) is green (467 passed, 24 pre-existing skips, 0
failed) and both golden tests are unchanged.

## Subtask-6 carry-over results (fixed alongside this subtask)

Three follow-ups from the Subtask-6 pluggable-`GatePolicy` refactor were
completed as part of Subtask 7:

1. **Config conflict detection** (`aios/memory/gating/factory.py`,
   commit `31a2cb4`). When `memory.gate_policy.mode` is set explicitly
   AND a legacy flag disagrees, `derive_mode` now raises
   `GatePolicyConfigError` at startup naming the conflict:
   `mode: static` + `adaptive_policy.enabled: true`; `mode: linucb` +
   `static_thresholds.enabled: true`; `mode: none` + either flag on. A
   matching, off, or unset legacy flag stays valid (the explicit mode is
   authoritative). Tests cover each conflict and each valid combination;
   the current `config.yaml` was confirmed consistent.

2. **Cerebrum tuned-search compat** (Cerebrum
   `benchmarks/shared_memory/threshold_search.py`, commit `1bb30ac`).
   `write_candidate_config` now also sets `gate_policy.mode: "static"`
   (best-effort, before the existing `static_thresholds.enabled: true` /
   `adaptive_policy.enabled: false` toggles) so a candidate config is
   consistent under the new conflict detection. Older configs without a
   `gate_policy` block still derive `static` from the two flags (the
   toggle is wrapped in try/except). `_full_search_driver.py` is a thin
   shell over `run_full_search` and needed no change. Verified by a live
   dry-run: a kernel started from a `write_candidate_config` output
   reported static mode via `/memory/gating_status`, and the real harness
   `verify_gating_status` pre-flight passed.

3. **`policy_pilot.py` GatePolicy update** (`scripts/policy_pilot.py`,
   commit `ec67b5e`). Manager construction now sets an explicit
   `gate_policy.mode` consistent with the flags each pilot mode wants;
   PolicyManager access moved from `m.policy` to
   `getattr(m.gate_policy, "policy", None)` (only `LinUCBPolicy` has a
   `.policy`; `NonePolicy` has none); the `kernel-shared` static-gate spy
   now targets `StaticPolicy.decide` and asserts the baseline builds a
   `NonePolicy`. `--mode calib` was run and confirmed to report the
   query-to-memory similarity distribution per gate; `off`,
   `kernel-shared`, `kernel-shared-tuned`, and `kernel-shared-wildcard`
   all pass.

### Known-broken tooling (NOT fixed — documented per the subtask)

Two in-process verification scripts reach into internals removed by the
Subtask-6 refactor and are known-broken. They were intentionally left
unfixed:

- `scripts/verify_mem0_reward_attribution.py`
- `scripts/verify_policy_trial_log.py`

Both access the pre-refactor internal API (e.g. `m.policy_logger`) that
no longer exists on `MemoryManager`. Repairing them is out of scope for
this subtask.

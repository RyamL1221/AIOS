"""Persistent learned-state store for the gate learner (Subtask 7).

``LearnerStore`` is a SQLite-backed sidecar that holds everything the
future gate learner learns, OUTSIDE Mem0 and surviving kernel restarts.
It is NOT wired into any request path yet — constructing it and calling
its methods has no effect on gate behavior; later subtasks read from and
write to it.

WHAT IT HOLDS (one table per concern, all rows scoped by ``namespace``):

* ``memory_stats``      — per-memory lifecycle counters (retrieved /
  injected / used / missing_piece), fact/memory type, the trial that
  wrote it, timestamps, and a "hot" flag. Used by the learner's
  per-memory value estimate and by the Subtask-19 merge/dedup pass.
* ``fact_type_stats``   — per-(llm_core, fact_type) aggregate counters
  (written / used / missed_due_to_reject) plus the current learned
  threshold ``tau`` (nullable). Drives per-fact-type threshold learning.
* ``pair_stats``        — per-(llm_core, sim_bin) redundancy co-injection
  counters (pairs co-injected / second_also_used), where ``sim_bin`` is a
  0.02-wide bin of MiniLM cosine similarity. Drives the redundancy gate's
  learned curve.
* ``skip_dataset``      — one training row per trial: features JSON +
  label (was any retrieved memory used), for the retrieval-skip model.
* ``gate_params``       — versioned parameter snapshots (params JSON,
  batch index, known-good flag, guardrail result JSON) for rollback.
* ``shadow_memories``   — (schema v2, Subtask 12) the text of writes that
  never made it into, or were removed from, the real store: novelty-gate
  rejects (``reason="rejected"``) and probation memories that expired
  (``reason="probation_expired"``). Shadow rows are never in Mem0, never
  retrieved, never injected; they exist so a later miss can be traced to
  the write that was turned away. Capped per user, oldest dropped first.

Schema v2 also adds the probation lifecycle fields to ``memory_stats``
(``tier``, ``user_id``, ``idle_trials``, ``probation_payload``). A v1
file is upgraded in place on open (``_migrate``).

Schema v3 (Subtask 14, the fast loop) adds per-trial outcome statistics:
``fl_*`` columns on ``memory_stats``, outcome counters on
``fact_type_stats`` (plus a ``memory_type`` column; the fact type already
names its memory type, so the key is unchanged), and the tables
``gate_bins`` (per gate / llm_core / memory_type / score bin),
``trial_stats`` (one row per trial) and the bookkeeping tables
``fl_applied`` (idempotency keys), ``fl_clocks``, ``fl_history`` /
``fl_base`` (discounting) and ``fl_refs`` (shadow ids). Raw counts are
integers; weighted miss sums are integer micro-units (weight x 1e6), so
every raw value is exact and independent of event arrival order. Each
row also keeps a discounted copy of its counters (``discounted`` JSON
at clock ``d_clock``), recomputed from the row's per-clock history in
clock order, so it too is independent of arrival order. A v2 file is
upgraded in place.

Schema v4 (Subtask 16, the batch loop) adds the learner's settings
state: ``bl_settings`` (active per-(gate, llm_core, memory_type)
thresholds that differ from their static initial value), ``bl_versions``
(the full settings of each settings version per llm_core),
``bl_history`` (settings history with provenance: proposal, evidence,
guardrail result, accepted / rolled back), ``bl_state`` (per-llm_core
batch-loop state: version, batch index, pending change, cooldowns) and
``bl_trials`` (one row per applied trial: reward, settings version,
exploration flag; the exploration ledger). Only new tables, so a v3
file is upgraded in place by creating them.

CONCURRENCY: a SINGLE sqlite3 connection (``check_same_thread=False``)
guarded by a re-entrant lock (``threading.RLock``), with the database in
WAL mode. Every public method takes the lock for its whole body, so all
writes serialize and ``apply_episode`` is all-or-nothing even across the
request threads, the scheduler, and the ConversationExtractor daemon.
This is the simplest arrangement to prove correct (one writer at a time,
one transaction boundary per method). WAL lets external readers — e.g.
``scripts/learner_store.py`` — open the same file read-only without
blocking the writer. Per-thread connections were rejected because
coordinating ``apply_episode``'s single-transaction atomicity across
independent connections is materially harder to reason about.

NO SQL LEAKS: all SQL lives in this module. Callers use typed methods
and receive dataclasses / plain dicts.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Sequence


# Schema version bumped on any incompatible table change. A file whose
# stored version is higher than this (written by newer code) is rejected
# loudly rather than silently misread.
SCHEMA_VERSION = 4

# Redundancy pair-similarity bin width (MiniLM cosine). A sim of 0.734
# lands in bin index int(0.734 / 0.02) = 36. Kept as a module constant
# so callers bin consistently and the doc/tool can reproduce it.
SIM_BIN_WIDTH = 0.02

# --------------------------------------------------------------------------
# Fast-loop statistics (schema v3)
# --------------------------------------------------------------------------
# Logical tables the fast loop writes counters to (``FastLoopBatch``).
FL_MEMORY = "memory"
FL_FACT = "fact"
FL_BIN = "bin"
FL_TABLES = (FL_MEMORY, FL_FACT, FL_BIN)

# Integer counter columns per logical table. Counters whose name starts
# with ``miss:`` / ``missw:`` are per-category maps kept in a JSON column
# (raw count / weighted micro-units).
FL_MEMORY_COUNTERS = (
    "fl_retrievals", "fl_kept", "fl_injected", "fl_used", "fl_unused",
    "fl_injected_tokens",
)
FL_FACT_COUNTERS = (
    "admits", "rejects", "updates", "noops", "probation_admits",
    "probation_promotions", "probation_expiries", "write_gate_misses",
    "write_gate_misses_w", "injected", "labeled_used", "labeled_unused",
)
FL_BIN_COUNTERS = (
    # retrieval (similarity)
    "kept_used", "kept_unused", "kept_not_injected", "dropped",
    "dropped_then_missed", "dropped_then_missed_w",
    # novelty (max_sim)
    "admitted", "admitted_later_used", "admitted_never_used", "rejected",
    "rejected_then_missed", "rejected_then_missed_w",
)
# Gates with bin tables.
GATE_RETRIEVAL = "retrieval"
GATE_NOVELTY = "novelty"
GATE_REDUNDANCY = "redundancy"
# Not a gate: candidates the retrieve gates kept that the injector's
# token budget / max_memories limit cut (Subtask 16 follow-up). Same
# counters as the redundancy bins (dropped / dropped_then_missed).
GATE_BUDGET = "budget"
FL_GATES = (GATE_RETRIEVAL, GATE_NOVELTY, GATE_REDUNDANCY)

# Weighted counters are stored as integer micro-units (weight x 1e6).
FL_MICRO = 1_000_000

# Discount history older than this many clocks behind a row's latest
# clock is folded into the row's base value (keeps history bounded).
FL_HISTORY_WINDOW = 64


class LearnerStoreError(RuntimeError):
    """Base error for the learner store."""


class SchemaVersionError(LearnerStoreError):
    """Raised when an existing DB's schema version is incompatible."""


# Shadow-row reasons.
SHADOW_REJECTED = "rejected"
SHADOW_PROBATION_EXPIRED = "probation_expired"
SHADOW_REASONS = (SHADOW_REJECTED, SHADOW_PROBATION_EXPIRED)

# memory_stats.tier values ('' = not tracked by the write tiers).
TIER_PROBATION = "probation"
TIER_ACTIVE = "active"
TIER_EXPIRED = "expired"


# --------------------------------------------------------------------------
# Typed rows returned to callers (no sqlite3.Row / SQL leaks past the store)
# --------------------------------------------------------------------------
@dataclass
class MemoryStat:
    """One ``memory_stats`` row."""

    namespace: str
    memory_id: str
    llm_core: str = ""
    fact_type: str = ""
    memory_type: str = ""
    written_trial_id: Optional[str] = None
    retrieved: int = 0
    injected: int = 0
    used: int = 0
    missing_piece: int = 0
    created_at: float = 0.0
    last_used_at: Optional[float] = None
    hot: int = 0
    # Schema v2 (write tiers). ``tier`` is '' for a memory the write
    # tiers never tracked; ``idle_trials`` counts the user's trials since
    # a probation memory was last retrieved; ``probation_payload`` keeps
    # what an expiry needs to build the shadow row.
    tier: str = ""
    user_id: str = ""
    idle_trials: int = 0
    probation_payload: Dict[str, Any] = field(default_factory=dict)


@dataclass
class ShadowMemory:
    """One ``shadow_memories`` row."""

    namespace: str
    shadow_id: str
    run_id: Optional[str] = None
    trial_id: Optional[str] = None
    user_id: str = ""
    llm_core: str = ""
    memory_type: str = ""
    fact_type: str = ""
    text: str = ""
    max_sim: Optional[float] = None
    threshold: Optional[float] = None
    nearest_memory_id: Optional[str] = None
    reason: str = SHADOW_REJECTED
    created_at: float = 0.0


@dataclass
class FactTypeStat:
    """One ``fact_type_stats`` row."""

    namespace: str
    llm_core: str
    fact_type: str
    written: int = 0
    used: int = 0
    missed_due_to_reject: int = 0
    tau: Optional[float] = None


@dataclass
class PairStat:
    """One ``pair_stats`` row."""

    namespace: str
    llm_core: str
    sim_bin: int
    pairs_co_injected: int = 0
    second_also_used: int = 0


@dataclass
class SkipRow:
    """One ``skip_dataset`` row."""

    namespace: str
    trial_id: str
    llm_core: str = ""
    features: Dict[str, Any] = field(default_factory=dict)
    label: int = 0
    created_at: float = 0.0


@dataclass
class GateParamSnapshot:
    """One ``gate_params`` row."""

    namespace: str
    snapshot_id: str
    llm_core: str = ""
    params: Dict[str, Any] = field(default_factory=dict)
    batch_index: int = 0
    known_good: int = 0
    guardrail_result: Dict[str, Any] = field(default_factory=dict)
    created_at: float = 0.0


# --------------------------------------------------------------------------
# Episode delta — one trial's worth of increments applied atomically
# --------------------------------------------------------------------------
@dataclass
class EpisodeDelta:
    """A batch of increments for ONE trial, applied all-or-nothing.

    Each list holds ``(key..., counter_deltas)`` tuples describing the
    increments to apply. ``apply_episode`` runs them in a single
    transaction; any error rolls the whole batch back.
    """

    # memory_id -> {counter: delta}. Counters: retrieved, injected,
    # used, missing_piece. A memory row is created if absent (using the
    # optional metadata in ``memory_meta`` for its static fields).
    memory_increments: Dict[str, Dict[str, int]] = field(
        default_factory=dict
    )
    # memory_id -> static field dict used ONLY when the row must be
    # created: {llm_core, fact_type, memory_type, written_trial_id,
    # hot, last_used_at}. Ignored for already-existing rows.
    memory_meta: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # (llm_core, fact_type) -> {counter: delta}. Counters: written,
    # used, missed_due_to_reject.
    fact_type_increments: Dict[tuple, Dict[str, int]] = field(
        default_factory=dict
    )
    # (llm_core, sim_bin) -> {counter: delta}. Counters:
    # pairs_co_injected, second_also_used.
    pair_increments: Dict[tuple, Dict[str, int]] = field(
        default_factory=dict
    )
    # Optional per-memory last_used_at stamps to set (max with existing).
    memory_last_used_at: Dict[str, float] = field(default_factory=dict)


@dataclass
class FastLoopBatch:
    """One fast-loop application (a trial, or late events of a trial),
    applied all-or-nothing by :meth:`LearnerStore.apply_fast_loop_batch`.

    ``contributions`` are ``(table, key, counter, clock, delta)`` with
    ``table`` in :data:`FL_TABLES` and integer ``delta``; each adds to
    the raw counter and to the row's discount history at ``clock``.
    """

    run_id: str
    trial_id: str
    gamma: float = 0.98
    # True when the trial is applied for the first time; False for late
    # events of an already-applied trial (informational).
    on_time: bool = True
    # trial_stats: full row on first application, else None.
    new_trial: Optional[Dict[str, Any]] = None
    # trial_stats increments / overwrites / per-category miss increments.
    trial_increments: Dict[str, int] = field(default_factory=dict)
    trial_set: Dict[str, Any] = field(default_factory=dict)
    trial_misses: Dict[str, int] = field(default_factory=dict)
    trial_misses_w: Dict[str, int] = field(default_factory=dict)
    # (scope, key) -> clock.
    clock_updates: Dict[tuple, int] = field(default_factory=dict)
    contributions: List[tuple] = field(default_factory=list)
    # memory_id -> fields set only where the stored value is empty.
    memory_meta: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # memory_id -> fields overwritten.
    memory_set: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    # memory_id -> {column: value} kept at the max.
    memory_max: Dict[str, Dict[str, int]] = field(default_factory=dict)
    # ref_id -> payload (shadow ids).
    refs: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    applied_keys: List[str] = field(default_factory=list)


class LearnerStore:
    """SQLite-backed learned-state store. Thread-safe, namespace-scoped.

    Every method is scoped to a single ``namespace`` (the default comes
    from the constructor). Pass ``namespace=...`` to a method to target a
    different one; the default namespace is used otherwise.
    """

    _MEMORY_COUNTERS = ("retrieved", "injected", "used", "missing_piece")
    _FACT_COUNTERS = ("written", "used", "missed_due_to_reject")
    _PAIR_COUNTERS = ("pairs_co_injected", "second_also_used")
    _TABLES = (
        "memory_stats", "fact_type_stats", "pair_stats",
        "skip_dataset", "gate_params", "shadow_memories",
        "gate_bins", "trial_stats", "fl_applied", "fl_clocks",
        "fl_history", "fl_base", "fl_refs",
    )

    def __init__(
        self,
        path: str,
        namespace: str = "default",
    ) -> None:
        """Open (creating if needed) the store at ``path``.

        Args:
            path: SQLite file path. Parent dirs are created. Use
                ``":memory:"`` for an ephemeral in-process DB (tests).
            namespace: Default namespace for methods that don't override
                it. Every row is scoped by namespace.

        Raises:
            SchemaVersionError: If an existing DB has an incompatible
                (newer) schema version.
        """
        self._path = path
        self._namespace = namespace
        self._lock = threading.RLock()

        if path != ":memory:":
            parent = os.path.dirname(os.path.abspath(path))
            os.makedirs(parent, exist_ok=True)

        # One shared connection across threads; the RLock serializes use.
        self._conn = sqlite3.connect(
            path, check_same_thread=False
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._init_schema()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------
    def _init_schema(self) -> None:
        """Create tables + set/verify the schema version.

        A ``schema_version`` table stores the single integer version.
        On an existing DB, a stored version GREATER than
        ``SCHEMA_VERSION`` (written by newer code) raises
        ``SchemaVersionError``. A LOWER stored version routes through
        ``_migrate``, which upgrades the file in place.
        """
        cur = self._conn.cursor()
        cur.execute(
            "CREATE TABLE IF NOT EXISTS schema_version ("
            "  id INTEGER PRIMARY KEY CHECK (id = 1),"
            "  version INTEGER NOT NULL"
            ")"
        )
        row = cur.execute(
            "SELECT version FROM schema_version WHERE id = 1"
        ).fetchone()

        if row is None:
            # Fresh DB: create tables, stamp the current version.
            self._create_tables(cur)
            cur.execute(
                "INSERT INTO schema_version (id, version) VALUES (1, ?)",
                (SCHEMA_VERSION,),
            )
            self._conn.commit()
            return

        stored = int(row["version"])
        if stored > SCHEMA_VERSION:
            raise SchemaVersionError(
                f"learner store at {self._path!r} has schema version "
                f"{stored}, newer than this code's {SCHEMA_VERSION}. "
                "Upgrade the kernel or point at a compatible store file."
            )
        if stored < SCHEMA_VERSION:
            # Upgrade in place: create any table that is new in this
            # version, then alter the existing ones, then restamp. One
            # transaction — a failed migration leaves the file at its
            # old version.
            try:
                self._create_tables(cur)
                self._migrate(cur, stored, SCHEMA_VERSION)
            except Exception:
                self._conn.rollback()
                raise
            cur.execute(
                "UPDATE schema_version SET version = ? WHERE id = 1",
                (SCHEMA_VERSION,),
            )
            self._conn.commit()
            return

        # Version matches: ensure tables exist (idempotent) and move on.
        self._create_tables(cur)
        self._conn.commit()

    # Columns added to ``memory_stats`` in schema v2: (name, DDL).
    _V2_MEMORY_COLUMNS = (
        ("tier", "TEXT NOT NULL DEFAULT ''"),
        ("user_id", "TEXT NOT NULL DEFAULT ''"),
        ("idle_trials", "INTEGER NOT NULL DEFAULT 0"),
        ("probation_payload", "TEXT"),
    )

    # Columns added in schema v3 (Subtask 14, fast loop): (name, DDL).
    _V3_MEMORY_COLUMNS = (
        *((c, "INTEGER NOT NULL DEFAULT 0") for c in FL_MEMORY_COUNTERS),
        ("last_injected_trial", "INTEGER"),
        ("last_used_trial", "INTEGER"),
        ("fl_misses", "TEXT NOT NULL DEFAULT '{}'"),
        ("fl_misses_w", "TEXT NOT NULL DEFAULT '{}'"),
        ("fl_run_id", "TEXT NOT NULL DEFAULT ''"),
        ("fl_admit_bin", "INTEGER"),
        ("fl_admit_llm_core", "TEXT NOT NULL DEFAULT ''"),
        ("fl_admit_memory_type", "TEXT NOT NULL DEFAULT ''"),
        ("fl_first_used_clock", "INTEGER"),
        ("fl_never_used", "INTEGER NOT NULL DEFAULT 0"),
        ("fl_discounted", "TEXT NOT NULL DEFAULT '{}'"),
        ("fl_d_clock", "INTEGER"),
    )
    _V3_FACT_COLUMNS = (
        ("memory_type", "TEXT NOT NULL DEFAULT ''"),
        *((c, "INTEGER NOT NULL DEFAULT 0") for c in FL_FACT_COUNTERS),
        ("discounted", "TEXT NOT NULL DEFAULT '{}'"),
        ("d_clock", "INTEGER"),
    )

    @staticmethod
    def _add_columns(cur: sqlite3.Cursor, table: str, columns) -> None:
        existing = {
            row["name"] for row in cur.execute(
                f"PRAGMA table_info({table})").fetchall()
        }
        for name, ddl in columns:
            if name not in existing:
                cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")

    def _migrate(self, cur: sqlite3.Cursor, frm: int, to: int) -> None:
        """Upgrade schema from ``frm`` to ``to`` in place.

        Ordered, idempotent steps. New TABLES are created by
        ``_create_tables`` (called first); this adds what CREATE TABLE IF
        NOT EXISTS cannot — new columns on tables that already exist.

        v1 -> v2 (Subtask 12): the probation lifecycle columns on
        ``memory_stats``. ``shadow_memories`` is a new table.

        v2 -> v3 (Subtask 14): the fast-loop columns on ``memory_stats``
        and ``fact_type_stats``. ``gate_bins``, ``trial_stats`` and the
        ``fl_*`` bookkeeping tables are new.

        v3 -> v4 (Subtask 16): only new tables (``bl_*``), created by
        ``_create_tables``; nothing to alter.
        """
        if frm < 2:
            self._add_columns(cur, "memory_stats", self._V2_MEMORY_COLUMNS)
        if frm < 3:
            self._add_columns(cur, "memory_stats", self._V3_MEMORY_COLUMNS)
            self._add_columns(cur, "fact_type_stats", self._V3_FACT_COLUMNS)

    @staticmethod
    def _create_tables(cur: sqlite3.Cursor) -> None:
        """Create all data tables if absent. Idempotent."""
        cur.execute(
            "CREATE TABLE IF NOT EXISTS memory_stats ("
            "  namespace TEXT NOT NULL,"
            "  memory_id TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL DEFAULT '',"
            "  fact_type TEXT NOT NULL DEFAULT '',"
            "  memory_type TEXT NOT NULL DEFAULT '',"
            "  written_trial_id TEXT,"
            "  retrieved INTEGER NOT NULL DEFAULT 0,"
            "  injected INTEGER NOT NULL DEFAULT 0,"
            "  used INTEGER NOT NULL DEFAULT 0,"
            "  missing_piece INTEGER NOT NULL DEFAULT 0,"
            "  created_at REAL NOT NULL DEFAULT 0,"
            "  last_used_at REAL,"
            "  hot INTEGER NOT NULL DEFAULT 0,"
            "  tier TEXT NOT NULL DEFAULT '',"
            "  user_id TEXT NOT NULL DEFAULT '',"
            "  idle_trials INTEGER NOT NULL DEFAULT 0,"
            "  probation_payload TEXT,"
            "  PRIMARY KEY (namespace, memory_id)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS shadow_memories ("
            "  namespace TEXT NOT NULL,"
            "  shadow_id TEXT NOT NULL,"
            "  run_id TEXT,"
            "  trial_id TEXT,"
            "  user_id TEXT NOT NULL DEFAULT '',"
            "  llm_core TEXT NOT NULL DEFAULT '',"
            "  memory_type TEXT NOT NULL DEFAULT '',"
            "  fact_type TEXT NOT NULL DEFAULT '',"
            "  text TEXT NOT NULL DEFAULT '',"
            "  max_sim REAL,"
            "  threshold REAL,"
            "  nearest_memory_id TEXT,"
            "  reason TEXT NOT NULL DEFAULT 'rejected',"
            "  created_at REAL NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, shadow_id)"
            ")"
        )
        cur.execute(
            "CREATE INDEX IF NOT EXISTS shadow_memories_user "
            "ON shadow_memories (namespace, user_id, created_at)"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fact_type_stats ("
            "  namespace TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  fact_type TEXT NOT NULL,"
            "  written INTEGER NOT NULL DEFAULT 0,"
            "  used INTEGER NOT NULL DEFAULT 0,"
            "  missed_due_to_reject INTEGER NOT NULL DEFAULT 0,"
            "  tau REAL,"
            "  PRIMARY KEY (namespace, llm_core, fact_type)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS pair_stats ("
            "  namespace TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  sim_bin INTEGER NOT NULL,"
            "  pairs_co_injected INTEGER NOT NULL DEFAULT 0,"
            "  second_also_used INTEGER NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, llm_core, sim_bin)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS skip_dataset ("
            "  namespace TEXT NOT NULL,"
            "  trial_id TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL DEFAULT '',"
            "  features TEXT NOT NULL DEFAULT '{}',"
            "  label INTEGER NOT NULL DEFAULT 0,"
            "  created_at REAL NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, trial_id)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS gate_params ("
            "  namespace TEXT NOT NULL,"
            "  snapshot_id TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL DEFAULT '',"
            "  params TEXT NOT NULL DEFAULT '{}',"
            "  batch_index INTEGER NOT NULL DEFAULT 0,"
            "  known_good INTEGER NOT NULL DEFAULT 0,"
            "  guardrail_result TEXT NOT NULL DEFAULT '{}',"
            "  created_at REAL NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, snapshot_id)"
            ")"
        )
        # ---- schema v3: fast-loop statistics ----
        # The v3 columns of memory_stats / fact_type_stats (idempotent;
        # a migrated file gets them again in _migrate, a no-op).
        LearnerStore._add_columns(
            cur, "memory_stats", LearnerStore._V3_MEMORY_COLUMNS)
        LearnerStore._add_columns(
            cur, "fact_type_stats", LearnerStore._V3_FACT_COLUMNS)
        bin_cols = "".join(
            f"  {c} INTEGER NOT NULL DEFAULT 0," for c in FL_BIN_COUNTERS)
        cur.execute(
            "CREATE TABLE IF NOT EXISTS gate_bins ("
            "  namespace TEXT NOT NULL,"
            "  gate TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  memory_type TEXT NOT NULL,"
            "  bin INTEGER NOT NULL,"
            + bin_cols +
            "  discounted TEXT NOT NULL DEFAULT '{}',"
            "  d_clock INTEGER,"
            "  PRIMARY KEY (namespace, gate, llm_core, memory_type, bin)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS trial_stats ("
            "  namespace TEXT NOT NULL,"
            "  run_id TEXT NOT NULL,"
            "  trial_id TEXT NOT NULL,"
            "  user_id TEXT NOT NULL DEFAULT '',"
            "  llm_core TEXT NOT NULL DEFAULT '',"
            "  user_clock INTEGER NOT NULL DEFAULT 0,"
            "  core_clock INTEGER NOT NULL DEFAULT 0,"
            "  block_tokens INTEGER NOT NULL DEFAULT 0,"
            "  injected_count INTEGER NOT NULL DEFAULT 0,"
            "  used_count INTEGER NOT NULL DEFAULT 0,"
            "  unused_count INTEGER NOT NULL DEFAULT 0,"
            "  misses TEXT NOT NULL DEFAULT '{}',"
            "  misses_w TEXT NOT NULL DEFAULT '{}',"
            "  missing_expected INTEGER NOT NULL DEFAULT 0,"
            "  reward REAL,"
            "  trial_index TEXT NOT NULL DEFAULT '{}',"
            "  PRIMARY KEY (namespace, run_id, trial_id)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fl_applied ("
            "  namespace TEXT NOT NULL,"
            "  run_id TEXT NOT NULL,"
            "  trial_id TEXT NOT NULL,"
            "  event_key TEXT NOT NULL,"
            "  PRIMARY KEY (namespace, run_id, trial_id, event_key)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fl_clocks ("
            "  namespace TEXT NOT NULL,"
            "  scope TEXT NOT NULL,"
            "  key TEXT NOT NULL,"
            "  clock INTEGER NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, scope, key)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fl_history ("
            "  namespace TEXT NOT NULL,"
            "  tbl TEXT NOT NULL,"
            "  row_key TEXT NOT NULL,"
            "  counter TEXT NOT NULL,"
            "  clock INTEGER NOT NULL,"
            "  delta INTEGER NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, tbl, row_key, counter, clock)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fl_base ("
            "  namespace TEXT NOT NULL,"
            "  tbl TEXT NOT NULL,"
            "  row_key TEXT NOT NULL,"
            "  counter TEXT NOT NULL,"
            "  base_clock INTEGER NOT NULL,"
            "  value REAL NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, tbl, row_key, counter)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS fl_refs ("
            "  namespace TEXT NOT NULL,"
            "  ref_id TEXT NOT NULL,"
            "  payload TEXT NOT NULL DEFAULT '{}',"
            "  PRIMARY KEY (namespace, ref_id)"
            ")"
        )
        # --- Schema v4 (Subtask 16): batch-loop settings state ---
        cur.execute(
            "CREATE TABLE IF NOT EXISTS bl_settings ("
            "  namespace TEXT NOT NULL,"
            "  gate TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  memory_type TEXT NOT NULL,"
            "  value REAL NOT NULL,"
            "  PRIMARY KEY (namespace, gate, llm_core, memory_type)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS bl_versions ("
            "  namespace TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  version INTEGER NOT NULL,"
            "  settings TEXT NOT NULL DEFAULT '{}',"
            "  PRIMARY KEY (namespace, llm_core, version)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS bl_history ("
            "  namespace TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  seq INTEGER NOT NULL,"
            "  entry TEXT NOT NULL DEFAULT '{}',"
            "  created_at REAL NOT NULL DEFAULT 0,"
            "  PRIMARY KEY (namespace, llm_core, seq)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS bl_state ("
            "  namespace TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL,"
            "  state TEXT NOT NULL DEFAULT '{}',"
            "  PRIMARY KEY (namespace, llm_core)"
            ")"
        )
        cur.execute(
            "CREATE TABLE IF NOT EXISTS bl_trials ("
            "  namespace TEXT NOT NULL,"
            "  run_id TEXT NOT NULL,"
            "  trial_id TEXT NOT NULL,"
            "  llm_core TEXT NOT NULL DEFAULT '',"
            "  core_clock INTEGER NOT NULL DEFAULT 0,"
            "  reward REAL,"
            "  settings_version INTEGER,"
            "  explore INTEGER NOT NULL DEFAULT 0,"
            "  explore_param TEXT,"
            "  PRIMARY KEY (namespace, run_id, trial_id)"
            ")"
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def _ns(self, namespace: Optional[str]) -> str:
        return namespace if namespace is not None else self._namespace

    @staticmethod
    def _now() -> float:
        return time.time()

    @staticmethod
    def sim_bin(similarity: float) -> int:
        """Map a MiniLM cosine similarity to its 0.02-wide bin index.

        Exposed so callers (and the doc/tool) bin identically to the
        store. Negative similarities clamp to bin 0.
        """
        if similarity < 0:
            return 0
        return int(similarity / SIM_BIN_WIDTH)

    # ------------------------------------------------------------------
    # memory_stats — reads
    # ------------------------------------------------------------------
    def get_memory_stats(
        self, memory_id: str, namespace: Optional[str] = None
    ) -> Optional[MemoryStat]:
        """Return the ``memory_stats`` row for one memory, or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_stats "
                "WHERE namespace = ? AND memory_id = ?",
                (ns, memory_id),
            ).fetchone()
        return self._row_to_memory_stat(row) if row else None

    def get_memory_stats_batch(
        self, memory_ids: Sequence[str], namespace: Optional[str] = None
    ) -> Dict[str, MemoryStat]:
        """Return a ``{memory_id: MemoryStat}`` map for the ids present.

        Ids with no row are simply absent from the returned dict.
        """
        ns = self._ns(namespace)
        if not memory_ids:
            return {}
        out: Dict[str, MemoryStat] = {}
        with self._lock:
            # Chunk to stay under SQLite's variable limit (999).
            ids = list(memory_ids)
            for i in range(0, len(ids), 900):
                chunk = ids[i : i + 900]
                placeholders = ",".join("?" for _ in chunk)
                rows = self._conn.execute(
                    "SELECT * FROM memory_stats WHERE namespace = ? "
                    f"AND memory_id IN ({placeholders})",
                    (ns, *chunk),
                ).fetchall()
                for row in rows:
                    stat = self._row_to_memory_stat(row)
                    out[stat.memory_id] = stat
        return out

    # ------------------------------------------------------------------
    # fact_type_stats — reads
    # ------------------------------------------------------------------
    def get_fact_type_stats(
        self,
        llm_core: str,
        fact_type: str,
        namespace: Optional[str] = None,
    ) -> Optional[FactTypeStat]:
        """Return one ``fact_type_stats`` row, or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM fact_type_stats "
                "WHERE namespace = ? AND llm_core = ? AND fact_type = ?",
                (ns, llm_core, fact_type),
            ).fetchone()
        return self._row_to_fact_type_stat(row) if row else None

    # ------------------------------------------------------------------
    # pair_stats — reads
    # ------------------------------------------------------------------
    def get_pair_stats(
        self,
        llm_core: str,
        sim_bin: int,
        namespace: Optional[str] = None,
    ) -> Optional[PairStat]:
        """Return the ``pair_stats`` row for one (llm_core, sim_bin)."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM pair_stats "
                "WHERE namespace = ? AND llm_core = ? AND sim_bin = ?",
                (ns, llm_core, sim_bin),
            ).fetchone()
        return self._row_to_pair_stat(row) if row else None

    # ------------------------------------------------------------------
    # skip_dataset — read (iterate)
    # ------------------------------------------------------------------
    def iter_skip_dataset(
        self, namespace: Optional[str] = None
    ) -> Iterator[SkipRow]:
        """Yield every ``skip_dataset`` row for the namespace.

        Materialized under the lock (so a concurrent writer can't
        invalidate the cursor), then yielded — safe for a training loop.
        """
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM skip_dataset WHERE namespace = ? "
                "ORDER BY created_at, trial_id",
                (ns,),
            ).fetchall()
        for row in rows:
            yield self._row_to_skip_row(row)

    # ------------------------------------------------------------------
    # gate_params — reads
    # ------------------------------------------------------------------
    def latest_snapshot(
        self, namespace: Optional[str] = None
    ) -> Optional[GateParamSnapshot]:
        """Return the most-recently-created ``gate_params`` snapshot."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM gate_params WHERE namespace = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (ns,),
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

    def latest_known_good_snapshot(
        self, namespace: Optional[str] = None
    ) -> Optional[GateParamSnapshot]:
        """Return the most-recent snapshot with ``known_good = 1``."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM gate_params WHERE namespace = ? "
                "AND known_good = 1 "
                "ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (ns,),
            ).fetchone()
        return self._row_to_snapshot(row) if row else None

    # ------------------------------------------------------------------
    # Increments
    # ------------------------------------------------------------------
    def increment_memory_stats(
        self,
        memory_id: str,
        *,
        retrieved: int = 0,
        injected: int = 0,
        used: int = 0,
        missing_piece: int = 0,
        llm_core: str = "",
        fact_type: str = "",
        memory_type: str = "",
        written_trial_id: Optional[str] = None,
        hot: Optional[int] = None,
        last_used_at: Optional[float] = None,
        namespace: Optional[str] = None,
    ) -> None:
        """Add to a memory's counters, creating the row if absent.

        Static fields (llm_core / fact_type / memory_type /
        written_trial_id) are set only when the row is first created;
        ``hot`` and ``last_used_at``, when provided, are updated in place
        (``last_used_at`` takes the max with any existing value).
        """
        ns = self._ns(namespace)
        with self._lock:
            self._increment_memory_locked(
                ns, memory_id,
                {
                    "retrieved": retrieved, "injected": injected,
                    "used": used, "missing_piece": missing_piece,
                },
                meta={
                    "llm_core": llm_core, "fact_type": fact_type,
                    "memory_type": memory_type,
                    "written_trial_id": written_trial_id,
                    "hot": hot, "last_used_at": last_used_at,
                },
            )
            self._conn.commit()

    def increment_fact_type_stats(
        self,
        llm_core: str,
        fact_type: str,
        *,
        written: int = 0,
        used: int = 0,
        missed_due_to_reject: int = 0,
        tau: Optional[float] = None,
        namespace: Optional[str] = None,
    ) -> None:
        """Add to a fact-type's counters, creating the row if absent.

        ``tau`` (the current learned threshold), when provided, is
        SET (overwrite), not incremented.
        """
        ns = self._ns(namespace)
        with self._lock:
            self._increment_fact_type_locked(
                ns, llm_core, fact_type,
                {
                    "written": written, "used": used,
                    "missed_due_to_reject": missed_due_to_reject,
                },
                tau=tau,
            )
            self._conn.commit()

    def increment_pair_stats(
        self,
        llm_core: str,
        sim_bin: int,
        *,
        pairs_co_injected: int = 0,
        second_also_used: int = 0,
        namespace: Optional[str] = None,
    ) -> None:
        """Add to a redundancy pair-bin's counters, creating if absent."""
        ns = self._ns(namespace)
        with self._lock:
            self._increment_pair_locked(
                ns, llm_core, sim_bin,
                {
                    "pairs_co_injected": pairs_co_injected,
                    "second_also_used": second_also_used,
                },
            )
            self._conn.commit()

    def set_fact_type_tau(
        self,
        llm_core: str,
        fact_type: str,
        tau: Optional[float],
        namespace: Optional[str] = None,
    ) -> None:
        """Set (or clear) the learned threshold for a fact type."""
        ns = self._ns(namespace)
        with self._lock:
            self._increment_fact_type_locked(
                ns, llm_core, fact_type, {}, tau=tau, tau_provided=True
            )
            self._conn.commit()

    def set_memory_hot(
        self,
        memory_id: str,
        hot: int,
        namespace: Optional[str] = None,
    ) -> None:
        """Set a memory's hot flag (creating the row if absent)."""
        ns = self._ns(namespace)
        with self._lock:
            self._increment_memory_locked(
                ns, memory_id, {}, meta={"hot": hot}
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Appends
    # ------------------------------------------------------------------
    def append_skip_row(
        self,
        trial_id: str,
        *,
        llm_core: str = "",
        features: Optional[Dict[str, Any]] = None,
        label: int = 0,
        created_at: Optional[float] = None,
        namespace: Optional[str] = None,
    ) -> None:
        """Insert a retrieval-skip training row (one per trial).

        Re-appending the same ``trial_id`` overwrites the prior row
        (``INSERT OR REPLACE``) so a re-run of a trial is idempotent.
        """
        ns = self._ns(namespace)
        ts = created_at if created_at is not None else self._now()
        payload = json.dumps(features or {}, sort_keys=True)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO skip_dataset "
                "(namespace, trial_id, llm_core, features, label, "
                " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (ns, trial_id, llm_core, payload, int(label), ts),
            )
            self._conn.commit()

    def append_snapshot(
        self,
        snapshot_id: str,
        *,
        llm_core: str = "",
        params: Optional[Dict[str, Any]] = None,
        batch_index: int = 0,
        known_good: int = 0,
        guardrail_result: Optional[Dict[str, Any]] = None,
        created_at: Optional[float] = None,
        namespace: Optional[str] = None,
    ) -> None:
        """Insert a versioned gate-parameter snapshot.

        Re-using a ``snapshot_id`` overwrites the prior snapshot
        (``INSERT OR REPLACE``).
        """
        ns = self._ns(namespace)
        ts = created_at if created_at is not None else self._now()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO gate_params "
                "(namespace, snapshot_id, llm_core, params, "
                " batch_index, known_good, guardrail_result, "
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ns, snapshot_id, llm_core,
                    json.dumps(params or {}, sort_keys=True),
                    int(batch_index), int(known_good),
                    json.dumps(guardrail_result or {}, sort_keys=True),
                    ts,
                ),
            )
            self._conn.commit()

    # ------------------------------------------------------------------
    # Maintenance
    # ------------------------------------------------------------------
    def merge_memory_stats(
        self,
        source_ids: Sequence[str],
        dest_id: str,
        namespace: Optional[str] = None,
    ) -> None:
        """Merge several memories' stats into one (Subtask 19 dedup).

        Sums the four counters across ``source_ids`` + ``dest_id`` into
        ``dest_id``, keeps the EARLIEST ``created_at`` and the LATEST
        ``last_used_at`` among all involved rows, ORs the ``hot`` flag,
        and preserves ``dest_id``'s static fields (llm_core / fact_type /
        memory_type / written_trial_id) — creating ``dest_id`` from a
        source's static fields if it did not previously exist. Source
        rows other than ``dest_id`` are deleted. One transaction.
        """
        ns = self._ns(namespace)
        involved = list(dict.fromkeys([*source_ids, dest_id]))
        with self._lock:
            try:
                rows = self.get_memory_stats_batch(involved, namespace=ns)
                if not rows:
                    return  # nothing to merge

                summed = {c: 0 for c in self._MEMORY_COUNTERS}
                created_ats: List[float] = []
                last_useds: List[float] = []
                hot = 0
                # Prefer dest's static fields; fall back to any source.
                static = None
                for mid in involved:
                    st = rows.get(mid)
                    if st is None:
                        continue
                    for c in self._MEMORY_COUNTERS:
                        summed[c] += getattr(st, c)
                    if st.created_at:
                        created_ats.append(st.created_at)
                    if st.last_used_at is not None:
                        last_useds.append(st.last_used_at)
                    hot = hot or st.hot
                    if mid == dest_id:
                        static = st
                    elif static is None:
                        static = st

                new_created = min(created_ats) if created_ats else self._now()
                new_last_used = max(last_useds) if last_useds else None

                # Delete every involved row, then write the merged dest.
                placeholders = ",".join("?" for _ in involved)
                self._conn.execute(
                    "DELETE FROM memory_stats WHERE namespace = ? "
                    f"AND memory_id IN ({placeholders})",
                    (ns, *involved),
                )
                self._conn.execute(
                    "INSERT INTO memory_stats "
                    "(namespace, memory_id, llm_core, fact_type, "
                    " memory_type, written_trial_id, retrieved, "
                    " injected, used, missing_piece, created_at, "
                    " last_used_at, hot) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ns, dest_id,
                        static.llm_core if static else "",
                        static.fact_type if static else "",
                        static.memory_type if static else "",
                        static.written_trial_id if static else None,
                        summed["retrieved"], summed["injected"],
                        summed["used"], summed["missing_piece"],
                        new_created, new_last_used, int(hot),
                    ),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def delete_memory_stats(
        self, memory_ids: Sequence[str], namespace: Optional[str] = None
    ) -> int:
        """Delete the given memories' stat rows. Returns rows removed."""
        ns = self._ns(namespace)
        if not memory_ids:
            return 0
        ids = list(memory_ids)
        removed = 0
        with self._lock:
            try:
                for i in range(0, len(ids), 900):
                    chunk = ids[i : i + 900]
                    placeholders = ",".join("?" for _ in chunk)
                    cur = self._conn.execute(
                        "DELETE FROM memory_stats WHERE namespace = ? "
                        f"AND memory_id IN ({placeholders})",
                        (ns, *chunk),
                    )
                    removed += cur.rowcount
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return removed

    def reset_namespace(self, namespace: Optional[str] = None) -> None:
        """Delete ALL rows for one namespace across every table.

        One transaction; other namespaces are untouched.
        """
        ns = self._ns(namespace)
        with self._lock:
            try:
                for table in self._TABLES:
                    self._conn.execute(
                        f"DELETE FROM {table} WHERE namespace = ?", (ns,)
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def list_namespaces(self) -> List[str]:
        """Return every namespace that has at least one row anywhere."""
        with self._lock:
            seen: set = set()
            for table in self._TABLES:
                for row in self._conn.execute(
                    f"SELECT DISTINCT namespace FROM {table}"
                ).fetchall():
                    seen.add(row["namespace"])
        return sorted(seen)

    def namespace_summary(
        self, namespace: Optional[str] = None
    ) -> Dict[str, Any]:
        """Return per-table row counts + the latest snapshot for a ns."""
        ns = self._ns(namespace)
        counts: Dict[str, int] = {}
        with self._lock:
            for table in self._TABLES:
                row = self._conn.execute(
                    f"SELECT COUNT(*) AS n FROM {table} "
                    "WHERE namespace = ?",
                    (ns,),
                ).fetchone()
                counts[table] = int(row["n"])
        latest = self.latest_snapshot(namespace=ns)
        return {
            "namespace": ns,
            "row_counts": counts,
            "latest_snapshot": latest,
            # Schema v2: shadow rows by (reason, memory_type) and tracked
            # memories by tier.
            "shadow_counts": self.shadow_counts(namespace=ns),
            "tier_counts": self.tier_counts(namespace=ns),
        }

    # ------------------------------------------------------------------
    # shadow_memories (schema v2)
    # ------------------------------------------------------------------
    def add_shadow(
        self,
        shadow_id: str,
        *,
        user_id: str = "",
        text: str = "",
        reason: str = SHADOW_REJECTED,
        run_id: Optional[str] = None,
        trial_id: Optional[str] = None,
        llm_core: str = "",
        memory_type: str = "",
        fact_type: str = "",
        max_sim: Optional[float] = None,
        threshold: Optional[float] = None,
        nearest_memory_id: Optional[str] = None,
        cap_per_user: Optional[int] = None,
        created_at: Optional[float] = None,
        namespace: Optional[str] = None,
    ) -> int:
        """Insert one shadow row, then enforce the per-user cap.

        When ``cap_per_user`` is given and the user now has more shadow
        rows than that, the OLDEST are deleted (by ``created_at``, then
        insertion order). Re-adding an existing ``shadow_id`` replaces
        it. Returns the number of rows dropped by the cap.
        """
        if reason not in SHADOW_REASONS:
            raise LearnerStoreError(
                f"shadow reason must be one of {SHADOW_REASONS}; "
                f"got {reason!r}"
            )
        ns = self._ns(namespace)
        ts = self._now() if created_at is None else float(created_at)
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT OR REPLACE INTO shadow_memories "
                    "(namespace, shadow_id, run_id, trial_id, user_id, "
                    " llm_core, memory_type, fact_type, text, max_sim, "
                    " threshold, nearest_memory_id, reason, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        ns, shadow_id, run_id,
                        None if trial_id is None else str(trial_id),
                        user_id or "", llm_core or "", memory_type or "",
                        fact_type or "", text or "", max_sim, threshold,
                        nearest_memory_id, reason, ts,
                    ),
                )
                dropped = 0
                if cap_per_user is not None and cap_per_user >= 0:
                    cur = self._conn.execute(
                        "DELETE FROM shadow_memories WHERE rowid IN ("
                        "  SELECT rowid FROM shadow_memories "
                        "  WHERE namespace = ? AND user_id = ? "
                        "  ORDER BY created_at DESC, rowid DESC "
                        "  LIMIT -1 OFFSET ?"
                        ")",
                        (ns, user_id or "", int(cap_per_user)),
                    )
                    dropped = cur.rowcount
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise
        return dropped

    def get_shadow(
        self, shadow_id: str, namespace: Optional[str] = None
    ) -> Optional[ShadowMemory]:
        """Return one shadow row, or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM shadow_memories "
                "WHERE namespace = ? AND shadow_id = ?",
                (ns, shadow_id),
            ).fetchone()
        return self._row_to_shadow(row) if row else None

    def list_shadow(
        self,
        user_id: Optional[str] = None,
        *,
        run_id: Optional[str] = None,
        reason: Optional[str] = None,
        namespace: Optional[str] = None,
    ) -> List[ShadowMemory]:
        """Shadow rows, oldest first, optionally filtered by user, run
        and reason."""
        ns = self._ns(namespace)
        where, vals = ["namespace = ?"], [ns]
        for column, value in (("user_id", user_id), ("run_id", run_id),
                              ("reason", reason)):
            if value is not None:
                where.append(f"{column} = ?")
                vals.append(value)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM shadow_memories WHERE "
                + " AND ".join(where)
                + " ORDER BY created_at ASC, rowid ASC",
                vals,
            ).fetchall()
        return [self._row_to_shadow(r) for r in rows]

    def shadow_counts(
        self, namespace: Optional[str] = None
    ) -> Dict[str, Dict[str, int]]:
        """``{reason: {memory_type: n}}`` for one namespace."""
        ns = self._ns(namespace)
        out: Dict[str, Dict[str, int]] = {}
        with self._lock:
            rows = self._conn.execute(
                "SELECT reason, memory_type, COUNT(*) AS n "
                "FROM shadow_memories WHERE namespace = ? "
                "GROUP BY reason, memory_type "
                "ORDER BY reason, memory_type",
                (ns,),
            ).fetchall()
        for row in rows:
            out.setdefault(row["reason"], {})[row["memory_type"]] = int(
                row["n"])
        return out

    # ------------------------------------------------------------------
    # Probation lifecycle on memory_stats (schema v2)
    # ------------------------------------------------------------------
    def register_probation(
        self,
        memory_id: str,
        *,
        user_id: str,
        llm_core: str = "",
        fact_type: str = "",
        memory_type: str = "",
        written_trial_id: Optional[str] = None,
        payload: Optional[Dict[str, Any]] = None,
        namespace: Optional[str] = None,
    ) -> None:
        """Start tracking ``memory_id`` as a probation memory.

        Creates the ``memory_stats`` row if absent and sets
        ``tier='probation'``, the owning ``user_id``, a zero idle count,
        and ``payload`` (what an expiry needs for the shadow row: text,
        run/trial id, max_sim, threshold, nearest memory id).
        """
        ns = self._ns(namespace)
        with self._lock:
            try:
                self._increment_memory_locked(
                    ns, memory_id, {},
                    meta={
                        "llm_core": llm_core, "fact_type": fact_type,
                        "memory_type": memory_type,
                        "written_trial_id": written_trial_id,
                    },
                )
                self._conn.execute(
                    "UPDATE memory_stats SET tier = ?, user_id = ?, "
                    "idle_trials = 0, probation_payload = ? "
                    "WHERE namespace = ? AND memory_id = ?",
                    (TIER_PROBATION, user_id or "",
                     json.dumps(payload or {}), ns, memory_id),
                )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def list_probation(
        self, user_id: Optional[str] = None,
        namespace: Optional[str] = None,
    ) -> List[MemoryStat]:
        """Memories currently on probation (optionally one user's),
        oldest first."""
        ns = self._ns(namespace)
        where, vals = ["namespace = ?", "tier = ?"], [ns, TIER_PROBATION]
        if user_id is not None:
            where.append("user_id = ?")
            vals.append(user_id)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_stats WHERE " + " AND ".join(where)
                + " ORDER BY created_at ASC, rowid ASC",
                vals,
            ).fetchall()
        return [self._row_to_memory_stat(r) for r in rows]

    def set_memory_tier(
        self, memory_id: str, tier: str, namespace: Optional[str] = None
    ) -> bool:
        """Set a tracked memory's tier. Returns False if it has no row."""
        ns = self._ns(namespace)
        with self._lock:
            cur = self._conn.execute(
                "UPDATE memory_stats SET tier = ? "
                "WHERE namespace = ? AND memory_id = ?",
                (tier, ns, memory_id),
            )
            self._conn.commit()
        return cur.rowcount > 0

    def set_idle_trials(
        self, memory_id: str, idle_trials: int,
        namespace: Optional[str] = None,
    ) -> None:
        """Set a probation memory's count of trials since retrieval."""
        ns = self._ns(namespace)
        with self._lock:
            self._conn.execute(
                "UPDATE memory_stats SET idle_trials = ? "
                "WHERE namespace = ? AND memory_id = ?",
                (int(idle_trials), ns, memory_id),
            )
            self._conn.commit()

    def tier_counts(
        self, namespace: Optional[str] = None
    ) -> Dict[str, int]:
        """``{tier: n}`` over memories the write tiers tracked."""
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT tier, COUNT(*) AS n FROM memory_stats "
                "WHERE namespace = ? AND tier != '' GROUP BY tier "
                "ORDER BY tier",
                (ns,),
            ).fetchall()
        return {row["tier"]: int(row["n"]) for row in rows}

    # ------------------------------------------------------------------
    # Atomic episode application
    # ------------------------------------------------------------------
    def apply_episode(
        self, delta: EpisodeDelta, namespace: Optional[str] = None
    ) -> None:
        """Apply one trial's increments in a SINGLE transaction.

        All of ``delta``'s memory / fact-type / pair increments are
        applied atomically: if any step raises, the whole batch rolls
        back and the store is left exactly as before the call. This is
        the primary write path for the learner's per-trial episode
        recording.
        """
        ns = self._ns(namespace)
        with self._lock:
            try:
                # memory_stats increments (+ optional row creation meta).
                for mid, counters in delta.memory_increments.items():
                    meta = dict(delta.memory_meta.get(mid, {}))
                    if mid in delta.memory_last_used_at:
                        meta["last_used_at"] = delta.memory_last_used_at[
                            mid
                        ]
                    self._increment_memory_locked(
                        ns, mid, counters, meta=meta
                    )
                # last_used_at-only stamps for memories with no counter
                # increment in this episode.
                for mid, lua in delta.memory_last_used_at.items():
                    if mid not in delta.memory_increments:
                        self._increment_memory_locked(
                            ns, mid, {}, meta={"last_used_at": lua}
                        )
                # fact_type_stats increments.
                for (llm, ft), counters in (
                    delta.fact_type_increments.items()
                ):
                    self._increment_fact_type_locked(
                        ns, llm, ft, counters
                    )
                # pair_stats increments.
                for (llm, sbin), counters in delta.pair_increments.items():
                    self._increment_pair_locked(ns, llm, sbin, counters)

                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    # ------------------------------------------------------------------
    # Fast-loop statistics (schema v3)
    # ------------------------------------------------------------------
    # Logical table -> (SQL table, key columns, discounted column,
    # discount-clock column).
    _FL_SQL = {
        FL_MEMORY: ("memory_stats", ("memory_id",), "fl_discounted",
                    "fl_d_clock"),
        FL_FACT: ("fact_type_stats", ("llm_core", "memory_type",
                                      "fact_type"), "discounted", "d_clock"),
        FL_BIN: ("gate_bins", ("gate", "llm_core", "memory_type", "bin"),
                 "discounted", "d_clock"),
    }
    # fact_type_stats is keyed by (llm_core, fact_type); memory_type is a
    # plain column (a fact type names its memory type).
    _FL_PK = {
        FL_MEMORY: ("memory_id",),
        FL_FACT: ("llm_core", "fact_type"),
        FL_BIN: ("gate", "llm_core", "memory_type", "bin"),
    }
    # Per-category map counters on memory_stats: prefix -> JSON column.
    _FL_MAPS = {"miss:": "fl_misses", "missw:": "fl_misses_w"}
    _TRIAL_INT_COLS = (
        "block_tokens", "injected_count", "used_count", "unused_count",
        "missing_expected",
    )

    @staticmethod
    def _fl_row_key(key: Sequence[Any]) -> str:
        return json.dumps(list(key), separators=(",", ":"))

    def fl_clock(self, scope: str, key: str,
                 namespace: Optional[str] = None) -> int:
        """Current fast-loop clock for ``(scope, key)`` (0 if unset).

        Scopes: ``"user"`` (a user's applied trials; memory rows decay on
        it) and ``"core"`` (an llm_core's applied trials; fact-type and
        gate-bin rows decay on it).
        """
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT clock FROM fl_clocks WHERE namespace = ? AND "
                "scope = ? AND key = ?", (ns, scope, key or ""),
            ).fetchone()
        return int(row["clock"]) if row else 0

    def get_trial_stats(self, run_id: str, trial_id: str,
                        namespace: Optional[str] = None
                        ) -> Optional[Dict[str, Any]]:
        """One ``trial_stats`` row as a dict, or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM trial_stats WHERE namespace = ? AND "
                "run_id = ? AND trial_id = ?",
                (ns, run_id or "", str(trial_id)),
            ).fetchone()
        return self._trial_row(row) if row else None

    def list_trial_stats(self, run_id: Optional[str] = None,
                         namespace: Optional[str] = None
                         ) -> List[Dict[str, Any]]:
        """``trial_stats`` rows (optionally one run's), in apply order."""
        ns = self._ns(namespace)
        where, vals = "namespace = ?", [ns]
        if run_id is not None:
            where += " AND run_id = ?"
            vals.append(run_id)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM trial_stats WHERE {where} "
                "ORDER BY run_id, user_id, user_clock, trial_id", vals,
            ).fetchall()
        return [self._trial_row(r) for r in rows]

    @staticmethod
    def _trial_row(row: sqlite3.Row) -> Dict[str, Any]:
        out = {k: row[k] for k in row.keys() if k != "namespace"}
        for k in ("misses", "misses_w", "trial_index"):
            out[k] = json.loads(out[k] or "{}")
        return out

    def fl_applied_keys(self, run_id: str, trial_id: str,
                        namespace: Optional[str] = None) -> set:
        """Event keys already applied for one trial."""
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT event_key FROM fl_applied WHERE namespace = ? AND "
                "run_id = ? AND trial_id = ?",
                (ns, run_id or "", str(trial_id)),
            ).fetchall()
        return {r["event_key"] for r in rows}

    def get_fl_memory(self, memory_id: str,
                      namespace: Optional[str] = None
                      ) -> Optional[Dict[str, Any]]:
        """A memory's fast-loop fields (and its static fields), or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memory_stats WHERE namespace = ? AND "
                "memory_id = ?", (ns, memory_id),
            ).fetchone()
        return self._fl_memory_row(row) if row else None

    _FL_MEMORY_FIELDS = (
        "memory_id", "user_id", "llm_core", "memory_type", "fact_type",
        "written_trial_id", *FL_MEMORY_COUNTERS, "last_injected_trial",
        "last_used_trial", "fl_misses", "fl_misses_w", "fl_run_id",
        "fl_admit_bin", "fl_admit_llm_core", "fl_admit_memory_type",
        "fl_first_used_clock", "fl_never_used", "fl_discounted",
        "fl_d_clock",
    )

    @classmethod
    def _fl_memory_row(cls, row: sqlite3.Row) -> Dict[str, Any]:
        out = {k: row[k] for k in cls._FL_MEMORY_FIELDS}
        for k in ("fl_misses", "fl_misses_w", "fl_discounted"):
            out[k] = json.loads(out[k] or "{}")
        return out

    def list_fl_memories(self, namespace: Optional[str] = None
                         ) -> List[Dict[str, Any]]:
        """Fast-loop fields of every memory the fast loop has touched."""
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_stats WHERE namespace = ? AND "
                "(fl_retrievals > 0 OR fl_injected > 0 OR fl_run_id != '' "
                " OR fl_misses != '{}') ORDER BY memory_id", (ns,),
            ).fetchall()
        return [self._fl_memory_row(r) for r in rows]

    def list_fact_type_stats(self, namespace: Optional[str] = None
                             ) -> List[Dict[str, Any]]:
        """Every ``fact_type_stats`` row as a dict."""
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM fact_type_stats WHERE namespace = ? "
                "ORDER BY llm_core, memory_type, fact_type", (ns,),
            ).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in r.keys() if k != "namespace"}
            d["discounted"] = json.loads(d.get("discounted") or "{}")
            out.append(d)
        return out

    def list_gate_bins(self, gate: Optional[str] = None,
                       namespace: Optional[str] = None
                       ) -> List[Dict[str, Any]]:
        """``gate_bins`` rows (optionally one gate's), ordered by key."""
        ns = self._ns(namespace)
        where, vals = "namespace = ?", [ns]
        if gate is not None:
            where += " AND gate = ?"
            vals.append(gate)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM gate_bins WHERE {where} "
                "ORDER BY gate, llm_core, memory_type, bin", vals,
            ).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in r.keys() if k != "namespace"}
            d["discounted"] = json.loads(d.get("discounted") or "{}")
            out.append(d)
        return out

    def get_fl_ref(self, ref_id: str, namespace: Optional[str] = None
                   ) -> Optional[Dict[str, Any]]:
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT payload FROM fl_refs WHERE namespace = ? AND "
                "ref_id = ?", (ns, ref_id),
            ).fetchone()
        return json.loads(row["payload"]) if row else None

    def list_fl_run_memories(self, run_id: str,
                             namespace: Optional[str] = None
                             ) -> List[Dict[str, Any]]:
        """Memories the fast loop recorded as admitted in ``run_id``."""
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_stats WHERE namespace = ? AND "
                "fl_run_id = ? ORDER BY memory_id", (ns, run_id),
            ).fetchall()
        return [self._fl_memory_row(r) for r in rows]

    def apply_fast_loop_batch(self, batch: FastLoopBatch,
                              namespace: Optional[str] = None) -> None:
        """Apply one fast-loop batch in a SINGLE transaction.

        Raw counters are integer adds (exact). For every touched row the
        discounted copy is recomputed from its per-clock history in clock
        order, so the stored state does not depend on the order in which
        late events arrive. History more than a
        :data:`FL_HISTORY_WINDOW` behind a row's latest clock is folded
        into the row's base value at fixed epoch boundaries.
        """
        ns = self._ns(namespace)
        run_id, trial_id = batch.run_id or "", str(batch.trial_id)
        with self._lock:
            try:
                cur = self._conn.cursor()
                if batch.new_trial is not None:
                    t = dict(batch.new_trial)
                    cur.execute(
                        "INSERT OR IGNORE INTO trial_stats "
                        "(namespace, run_id, trial_id, user_id, llm_core, "
                        " user_clock, core_clock, missing_expected, reward) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (ns, run_id, trial_id, t.get("user_id") or "",
                         t.get("llm_core") or "",
                         int(t.get("user_clock") or 0),
                         int(t.get("core_clock") or 0),
                         int(t.get("missing_expected") or 0),
                         t.get("reward")),
                    )
                self._fl_update_trial(cur, ns, run_id, trial_id, batch)
                for (scope, key), clock in batch.clock_updates.items():
                    cur.execute(
                        "INSERT INTO fl_clocks (namespace, scope, key, "
                        "clock) VALUES (?, ?, ?, ?) ON CONFLICT(namespace, "
                        "scope, key) DO UPDATE SET clock = "
                        "MAX(clock, excluded.clock)",
                        (ns, scope, key or "", int(clock)),
                    )
                for ref_id, payload in batch.refs.items():
                    cur.execute(
                        "INSERT OR REPLACE INTO fl_refs (namespace, ref_id, "
                        "payload) VALUES (?, ?, ?)",
                        (ns, ref_id, json.dumps(payload, sort_keys=True)),
                    )
                for mid in (set(batch.memory_meta) | set(batch.memory_set)
                            | set(batch.memory_max)):
                    self._fl_ensure_row(cur, ns, FL_MEMORY, (mid,))
                for mid, meta in batch.memory_meta.items():
                    for col, val in meta.items():
                        if val in (None, ""):
                            continue
                        cur.execute(
                            f"UPDATE memory_stats SET {col} = ? WHERE "
                            f"namespace = ? AND memory_id = ? AND "
                            f"({col} IS NULL OR {col} = '')",
                            (val, ns, mid),
                        )
                for mid, sets in batch.memory_set.items():
                    for col, val in sets.items():
                        cur.execute(
                            f"UPDATE memory_stats SET {col} = ? WHERE "
                            "namespace = ? AND memory_id = ?",
                            (val, ns, mid),
                        )
                for mid, maxes in batch.memory_max.items():
                    for col, val in maxes.items():
                        cur.execute(
                            f"UPDATE memory_stats SET {col} = "
                            f"MAX(COALESCE({col}, ?), ?) WHERE "
                            "namespace = ? AND memory_id = ?",
                            (int(val), int(val), ns, mid),
                        )
                touched = self._fl_apply_contributions(
                    cur, ns, batch.contributions)
                for tbl, key in sorted(touched):
                    self._fl_recompute_discounted(
                        cur, ns, tbl, json.loads(key), batch.gamma)
                for k in batch.applied_keys:
                    cur.execute(
                        "INSERT OR IGNORE INTO fl_applied (namespace, "
                        "run_id, trial_id, event_key) VALUES (?, ?, ?, ?)",
                        (ns, run_id, trial_id, k),
                    )
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def _fl_update_trial(self, cur, ns, run_id, trial_id,
                         batch: FastLoopBatch) -> None:
        if not (batch.trial_increments or batch.trial_set
                or batch.trial_misses or batch.trial_misses_w):
            return
        row = cur.execute(
            "SELECT misses, misses_w FROM trial_stats WHERE namespace = ? "
            "AND run_id = ? AND trial_id = ?", (ns, run_id, trial_id),
        ).fetchone()
        if row is None:
            return
        sets, vals = [], []
        for col, d in batch.trial_increments.items():
            if col not in self._TRIAL_INT_COLS:
                raise LearnerStoreError(f"unknown trial counter {col!r}")
            sets.append(f"{col} = {col} + ?")
            vals.append(int(d))
        for col, val in batch.trial_set.items():
            if col not in ("reward", "trial_index", "user_id", "llm_core"):
                raise LearnerStoreError(f"unknown trial field {col!r}")
            sets.append(f"{col} = ?")
            vals.append(
                json.dumps(val, sort_keys=True) if col == "trial_index"
                else val)
        for col, add in (("misses", batch.trial_misses),
                         ("misses_w", batch.trial_misses_w)):
            if add:
                cur_map = json.loads(row[col] or "{}")
                for cat, d in add.items():
                    cur_map[cat] = int(cur_map.get(cat, 0)) + int(d)
                sets.append(f"{col} = ?")
                vals.append(json.dumps(cur_map, sort_keys=True))
        if sets:
            cur.execute(
                f"UPDATE trial_stats SET {', '.join(sets)} WHERE "
                "namespace = ? AND run_id = ? AND trial_id = ?",
                (*vals, ns, run_id, trial_id),
            )

    def _fl_ensure_row(self, cur, ns, tbl, key) -> None:
        sql_table, key_cols, _, _ = self._FL_SQL[tbl]
        if tbl == FL_MEMORY:
            cur.execute(
                "INSERT OR IGNORE INTO memory_stats (namespace, memory_id, "
                "created_at) VALUES (?, ?, 0)", (ns, key[0]),
            )
            return
        cols = ", ".join(key_cols)
        marks = ", ".join("?" for _ in key_cols)
        cur.execute(
            f"INSERT OR IGNORE INTO {sql_table} (namespace, {cols}) "
            f"VALUES (?, {marks})", (ns, *key),
        )

    def _fl_where(self, tbl, key):
        """WHERE clause + values for a fast-loop row (namespace first)."""
        key_cols = self._FL_SQL[tbl][1]
        pk = self._FL_PK[tbl]
        named = dict(zip(key_cols, key))
        clause = " AND ".join(f"{c} = ?" for c in pk)
        return clause, [named[c] for c in pk]

    def _fl_apply_contributions(self, cur, ns, contributions) -> set:
        """Raw adds + history rows. Returns the touched (tbl, row_key)."""
        touched = set()
        for tbl, key, counter, clock, delta in contributions:
            delta = int(delta)
            if tbl not in self._FL_SQL:
                raise LearnerStoreError(f"unknown fast-loop table {tbl!r}")
            key = tuple(key)
            self._fl_ensure_row(cur, ns, tbl, key)
            if tbl == FL_FACT:
                # memory_type is a plain column on fact_type_stats.
                cur.execute(
                    "UPDATE fact_type_stats SET memory_type = ? WHERE "
                    "namespace = ? AND llm_core = ? AND fact_type = ? AND "
                    "memory_type = ''", (key[1], ns, key[0], key[2]),
                )
            sql_table = self._FL_SQL[tbl][0]
            clause, wvals = self._fl_where(tbl, key)
            prefix = next(
                (p for p in self._FL_MAPS if counter.startswith(p)), None)
            if prefix is not None:
                if tbl != FL_MEMORY:
                    raise LearnerStoreError(
                        f"map counter {counter!r} on table {tbl!r}")
                col = self._FL_MAPS[prefix]
                cat = counter[len(prefix):]
                row = cur.execute(
                    f"SELECT {col} FROM memory_stats WHERE namespace = ? "
                    f"AND {clause}", (ns, *wvals),
                ).fetchone()
                cur_map = json.loads(row[col] or "{}")
                cur_map[cat] = int(cur_map.get(cat, 0)) + delta
                cur.execute(
                    f"UPDATE memory_stats SET {col} = ? WHERE namespace = ? "
                    f"AND {clause}",
                    (json.dumps(cur_map, sort_keys=True), ns, *wvals),
                )
            else:
                allowed = {
                    FL_MEMORY: FL_MEMORY_COUNTERS,
                    FL_FACT: FL_FACT_COUNTERS, FL_BIN: FL_BIN_COUNTERS,
                }[tbl]
                if counter not in allowed:
                    raise LearnerStoreError(
                        f"unknown counter {counter!r} for table {tbl!r}")
                cur.execute(
                    f"UPDATE {sql_table} SET {counter} = {counter} + ? "
                    f"WHERE namespace = ? AND {clause}",
                    (delta, ns, *wvals),
                )
            row_key = self._fl_row_key(key)
            cur.execute(
                "INSERT INTO fl_history (namespace, tbl, row_key, counter, "
                "clock, delta) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(namespace, tbl, row_key, counter, clock) "
                "DO UPDATE SET delta = delta + excluded.delta",
                (ns, tbl, row_key, counter, int(clock), delta),
            )
            # A credit moved to an earlier clock (+1 / -1) leaves a zero
            # row; drop it so it cannot move the row's latest clock.
            cur.execute(
                "DELETE FROM fl_history WHERE namespace = ? AND tbl = ? "
                "AND row_key = ? AND counter = ? AND clock = ? AND "
                "delta = 0", (ns, tbl, row_key, counter, int(clock)),
            )
            touched.add((tbl, row_key))
        return touched

    def _fl_recompute_discounted(self, cur, ns, tbl, key, gamma,
                                 compact=True) -> None:
        """Recompute a row's discounted counters from base + history.

        value(T) = base * g^(T - base_clock) + sum(delta_c * g^(T - c)),
        with T the row's latest clock, evaluated in clock order. History
        at or before the epoch boundary ``h`` (the largest multiple of
        :data:`FL_HISTORY_WINDOW` at least one window behind T) is folded
        into the base one epoch at a time. Both steps depend only on the
        set of (clock, delta) contributions, never on the order they were
        written in, so online and offline application give identical
        floats. (A contribution older than an already-folded epoch — more
        than a window late — is added into the base directly; that is the
        one inexact case.)
        """
        W = FL_HISTORY_WINDOW
        g = float(gamma)
        row_key = self._fl_row_key(key)
        hist = cur.execute(
            "SELECT counter, clock, delta FROM fl_history WHERE "
            "namespace = ? AND tbl = ? AND row_key = ? "
            "ORDER BY counter, clock", (ns, tbl, row_key),
        ).fetchall()
        bases = {
            r["counter"]: (int(r["base_clock"]), float(r["value"]))
            for r in cur.execute(
                "SELECT counter, base_clock, value FROM fl_base WHERE "
                "namespace = ? AND tbl = ? AND row_key = ?",
                (ns, tbl, row_key),
            ).fetchall()
        }
        by_counter: Dict[str, List[tuple]] = {}
        for r in hist:
            by_counter.setdefault(r["counter"], []).append(
                (int(r["clock"]), int(r["delta"])))
        clocks = [c for items in by_counter.values() for c, _ in items]
        clocks += [b[0] for b in bases.values()]
        if not clocks:
            return
        latest = max(clocks)
        horizon = ((latest - W) // W) * W if latest >= W else None

        for counter in sorted(set(by_counter) | set(bases)):
            items = by_counter.get(counter, [])
            b_clock, b_val = bases.get(counter, (None, 0.0))
            changed = False
            if b_clock is not None:
                late = [(c, d) for c, d in items if c <= b_clock]
                for c, d in late:
                    b_val += d * (g ** (b_clock - c))
                    changed = True
                items = [(c, d) for c, d in items if c > b_clock]
            if (compact and horizon is not None and items
                    and (b_clock is None or horizon > b_clock)
                    and items[0][0] <= horizon):
                if b_clock is None:
                    b_clock = ((items[0][0] - 1) // W) * W
                    b_val = 0.0
                e = b_clock
                while e < horizon:
                    e_next = e + W
                    val, prev = b_val, e
                    for c, d in items:
                        if e < c <= e_next:
                            val = val * (g ** (c - prev)) + d
                            prev = c
                    b_val = val * (g ** (e_next - prev))
                    e = e_next
                b_clock = horizon
                items = [(c, d) for c, d in items if c > horizon]
                changed = True
            if changed:
                cur.execute(
                    "DELETE FROM fl_history WHERE namespace = ? AND tbl = ? "
                    "AND row_key = ? AND counter = ? AND clock <= ?",
                    (ns, tbl, row_key, counter, b_clock),
                )
                cur.execute(
                    "INSERT OR REPLACE INTO fl_base (namespace, tbl, "
                    "row_key, counter, base_clock, value) VALUES "
                    "(?, ?, ?, ?, ?, ?)",
                    (ns, tbl, row_key, counter, b_clock, b_val),
                )
            bases[counter] = (b_clock, b_val)
            by_counter[counter] = items

        values: Dict[str, float] = {}
        for counter in sorted(set(by_counter) | set(bases)):
            b_clock, val = bases.get(counter, (None, 0.0))
            prev = b_clock
            for c, d in by_counter.get(counter, []):
                if prev is not None:
                    val = val * (g ** (c - prev))
                val = val + d
                prev = c
            if prev is not None:
                val = val * (g ** (latest - prev))
            values[counter] = val
        sql_table, _, disc_col, clock_col = self._FL_SQL[tbl]
        clause, wvals = self._fl_where(tbl, key)
        cur.execute(
            f"UPDATE {sql_table} SET {disc_col} = ?, {clock_col} = ? "
            f"WHERE namespace = ? AND {clause}",
            (json.dumps(values, sort_keys=True), latest, ns, *wvals),
        )

    def fast_loop_snapshot(self, run_id: Optional[str] = None,
                           namespace: Optional[str] = None
                           ) -> Dict[str, Any]:
        """Canonical, timestamp-free dump of the fast-loop state.

        Two stores hold the same fast-loop state iff their snapshots are
        equal (compare ``json.dumps(snapshot, sort_keys=True)``). With
        ``run_id`` only that run's ``trial_stats`` / applied keys are
        included (the aggregate tables are namespace-wide).
        """
        ns = self._ns(namespace)
        with self._lock:
            def rows(sql, vals):
                return [
                    {k: r[k] for k in r.keys() if k != "namespace"}
                    for r in self._conn.execute(sql, vals).fetchall()
                ]

            run_filter, run_vals = "", []
            if run_id is not None:
                run_filter, run_vals = " AND run_id = ?", [run_id]
            snap = {
                "memories": self.list_fl_memories(namespace=ns),
                "fact_types": [
                    {k: v for k, v in r.items()
                     if k not in ("written", "used", "missed_due_to_reject",
                                  "tau")}
                    for r in self.list_fact_type_stats(namespace=ns)
                ],
                "gate_bins": self.list_gate_bins(namespace=ns),
                "trials": [
                    t for t in self.list_trial_stats(namespace=ns)
                    if run_id is None or t["run_id"] == run_id
                ],
                "clocks": rows(
                    "SELECT scope, key, clock FROM fl_clocks WHERE "
                    "namespace = ? ORDER BY scope, key", [ns]),
                "history": rows(
                    "SELECT tbl, row_key, counter, clock, delta FROM "
                    "fl_history WHERE namespace = ? ORDER BY tbl, row_key, "
                    "counter, clock", [ns]),
                "base": rows(
                    "SELECT tbl, row_key, counter, base_clock, value FROM "
                    "fl_base WHERE namespace = ? ORDER BY tbl, row_key, "
                    "counter", [ns]),
                "refs": rows(
                    "SELECT ref_id, payload FROM fl_refs WHERE namespace = ? "
                    "ORDER BY ref_id", [ns]),
                "applied": rows(
                    "SELECT run_id, trial_id, event_key FROM fl_applied "
                    "WHERE namespace = ?" + run_filter +
                    " ORDER BY run_id, trial_id, event_key",
                    [ns, *run_vals]),
            }
        return snap

    # ------------------------------------------------------------------
    # Batch loop (schema v4, Subtask 16)
    # ------------------------------------------------------------------
    def bl_settings(self, llm_core: Optional[str] = None,
                    namespace: Optional[str] = None
                    ) -> Dict[tuple, float]:
        """Active learner settings ``{(gate, llm_core, memory_type):
        value}`` (only parameters a batch has changed)."""
        ns = self._ns(namespace)
        where, vals = "namespace = ?", [ns]
        if llm_core is not None:
            where += " AND llm_core = ?"
            vals.append(llm_core)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT gate, llm_core, memory_type, value FROM "
                f"bl_settings WHERE {where} ORDER BY gate, llm_core, "
                "memory_type", vals).fetchall()
        return {(r["gate"], r["llm_core"], r["memory_type"]): r["value"]
                for r in rows}

    def bl_state(self, llm_core: str, namespace: Optional[str] = None
                 ) -> Optional[Dict[str, Any]]:
        """One llm_core's batch-loop state dict, or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT state FROM bl_state WHERE namespace = ? AND "
                "llm_core = ?", (ns, llm_core)).fetchone()
        return json.loads(row["state"]) if row else None

    def bl_cores(self, namespace: Optional[str] = None) -> List[str]:
        """llm_cores with batch-loop state."""
        ns = self._ns(namespace)
        with self._lock:
            rows = self._conn.execute(
                "SELECT llm_core FROM bl_state WHERE namespace = ? "
                "ORDER BY llm_core", (ns,)).fetchall()
        return [r["llm_core"] for r in rows]

    def bl_version_settings(self, llm_core: str, version: int,
                            namespace: Optional[str] = None
                            ) -> Optional[Dict[str, float]]:
        """The full settings of one settings version (keys
        ``"gate|memory_type"``), or None."""
        ns = self._ns(namespace)
        with self._lock:
            row = self._conn.execute(
                "SELECT settings FROM bl_versions WHERE namespace = ? AND "
                "llm_core = ? AND version = ?",
                (ns, llm_core, int(version))).fetchone()
        return json.loads(row["settings"]) if row else None

    def bl_history(self, llm_core: Optional[str] = None,
                   namespace: Optional[str] = None
                   ) -> List[Dict[str, Any]]:
        """Settings history entries (oldest first), each with ``seq``
        and ``llm_core``."""
        ns = self._ns(namespace)
        where, vals = "namespace = ?", [ns]
        if llm_core is not None:
            where += " AND llm_core = ?"
            vals.append(llm_core)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT llm_core, seq, entry FROM bl_history WHERE "
                f"{where} ORDER BY llm_core, seq", vals).fetchall()
        return [dict(json.loads(r["entry"]), seq=r["seq"],
                     llm_core=r["llm_core"]) for r in rows]

    def bl_put_trial(self, row: Dict[str, Any],
                     namespace: Optional[str] = None) -> None:
        """Insert or replace one ``bl_trials`` row."""
        ns = self._ns(namespace)
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO bl_trials (namespace, run_id, "
                "trial_id, llm_core, core_clock, reward, settings_version, "
                "explore, explore_param) VALUES (?,?,?,?,?,?,?,?,?)",
                (ns, row.get("run_id") or "", str(row["trial_id"]),
                 row.get("llm_core") or "", int(row.get("core_clock") or 0),
                 row.get("reward"), row.get("settings_version"),
                 1 if row.get("explore") else 0,
                 json.dumps(row["explore_param"], sort_keys=True)
                 if row.get("explore_param") else None))
            self._conn.commit()

    def bl_trials(self, llm_core: Optional[str] = None,
                  namespace: Optional[str] = None
                  ) -> List[Dict[str, Any]]:
        """``bl_trials`` rows in core-clock order."""
        ns = self._ns(namespace)
        where, vals = "namespace = ?", [ns]
        if llm_core is not None:
            where += " AND llm_core = ?"
            vals.append(llm_core)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM bl_trials WHERE {where} ORDER BY llm_core, "
                "core_clock, run_id, trial_id", vals).fetchall()
        out = []
        for r in rows:
            d = {k: r[k] for k in r.keys() if k != "namespace"}
            d["explore"] = bool(d["explore"])
            d["explore_param"] = (json.loads(d["explore_param"])
                                  if d["explore_param"] else None)
            out.append(d)
        return out

    def bl_apply(self, llm_core: str, state: Dict[str, Any],
                 settings: Optional[Dict[tuple, Optional[float]]] = None,
                 versions: Optional[Dict[int, Dict[str, float]]] = None,
                 history: Sequence[Dict[str, Any]] = (),
                 namespace: Optional[str] = None) -> None:
        """Apply one batch's outcome in a SINGLE transaction: the
        llm_core's state, changed settings (value None deletes the row,
        i.e. back to the initial value), new settings versions
        (``{version: full settings}``) and history entries (appended
        with consecutive ``seq``)."""
        ns = self._ns(namespace)
        with self._lock:
            try:
                cur = self._conn.cursor()
                cur.execute(
                    "INSERT OR REPLACE INTO bl_state (namespace, llm_core, "
                    "state) VALUES (?,?,?)",
                    (ns, llm_core, json.dumps(state, sort_keys=True)))
                for (gate, core, mt), value in (settings or {}).items():
                    if value is None:
                        cur.execute(
                            "DELETE FROM bl_settings WHERE namespace = ? "
                            "AND gate = ? AND llm_core = ? AND "
                            "memory_type = ?", (ns, gate, core, mt))
                    else:
                        cur.execute(
                            "INSERT OR REPLACE INTO bl_settings (namespace, "
                            "gate, llm_core, memory_type, value) VALUES "
                            "(?,?,?,?,?)", (ns, gate, core, mt,
                                            float(value)))
                for version, vs in sorted((versions or {}).items()):
                    cur.execute(
                        "INSERT OR REPLACE INTO bl_versions (namespace, "
                        "llm_core, version, settings) VALUES (?,?,?,?)",
                        (ns, llm_core, int(version),
                         json.dumps(vs or {}, sort_keys=True)))
                if history:
                    row = cur.execute(
                        "SELECT MAX(seq) AS m FROM bl_history WHERE "
                        "namespace = ? AND llm_core = ?",
                        (ns, llm_core)).fetchone()
                    seq = int(row["m"] or 0)
                    for entry in history:
                        seq += 1
                        cur.execute(
                            "INSERT INTO bl_history (namespace, llm_core, "
                            "seq, entry, created_at) VALUES (?,?,?,?,?)",
                            (ns, llm_core, seq,
                             json.dumps(entry, sort_keys=True),
                             self._now()))
                self._conn.commit()
            except Exception:
                self._conn.rollback()
                raise

    def batch_loop_snapshot(self, namespace: Optional[str] = None
                            ) -> Dict[str, Any]:
        """Canonical, timestamp-free dump of the batch-loop state (two
        stores hold the same settings trajectory iff equal)."""
        ns = self._ns(namespace)
        with self._lock:
            versions = [
                {"llm_core": r["llm_core"], "version": r["version"],
                 "settings": json.loads(r["settings"])}
                for r in self._conn.execute(
                    "SELECT llm_core, version, settings FROM bl_versions "
                    "WHERE namespace = ? ORDER BY llm_core, version",
                    (ns,)).fetchall()]
        return {
            "settings": sorted(
                [list(k) + [v] for k, v in self.bl_settings(
                    namespace=ns).items()]),
            "state": {c: self.bl_state(c, namespace=ns)
                      for c in self.bl_cores(namespace=ns)},
            "versions": versions,
            "history": self.bl_history(namespace=ns),
            "trials": self.bl_trials(namespace=ns),
        }

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def close(self) -> None:
        """Close the underlying connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "LearnerStore":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Locked internals (NO commit — callers own the transaction boundary)
    # ------------------------------------------------------------------
    def _increment_memory_locked(
        self,
        ns: str,
        memory_id: str,
        counters: Dict[str, int],
        meta: Dict[str, Any],
    ) -> None:
        """Upsert-and-add for one memory row. Assumes the lock is held.

        Does NOT commit. Used by both the single-shot increment methods
        (which commit) and ``apply_episode`` (one commit for the batch).
        """
        row = self._conn.execute(
            "SELECT * FROM memory_stats "
            "WHERE namespace = ? AND memory_id = ?",
            (ns, memory_id),
        ).fetchone()

        if row is None:
            created_at = self._now()
            lua = meta.get("last_used_at")
            self._conn.execute(
                "INSERT INTO memory_stats "
                "(namespace, memory_id, llm_core, fact_type, "
                " memory_type, written_trial_id, retrieved, injected, "
                " used, missing_piece, created_at, last_used_at, hot) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    ns, memory_id,
                    meta.get("llm_core", "") or "",
                    meta.get("fact_type", "") or "",
                    meta.get("memory_type", "") or "",
                    meta.get("written_trial_id"),
                    int(counters.get("retrieved", 0)),
                    int(counters.get("injected", 0)),
                    int(counters.get("used", 0)),
                    int(counters.get("missing_piece", 0)),
                    created_at, lua,
                    int(meta.get("hot") or 0),
                ),
            )
            return

        # Existing row: add counters, update in-place fields.
        sets = []
        vals: List[Any] = []
        for c in self._MEMORY_COUNTERS:
            d = int(counters.get(c, 0))
            if d:
                sets.append(f"{c} = {c} + ?")
                vals.append(d)
        if meta.get("hot") is not None:
            sets.append("hot = ?")
            vals.append(int(meta["hot"]))
        if meta.get("last_used_at") is not None:
            # Keep the max (latest) last_used_at.
            sets.append(
                "last_used_at = MAX(COALESCE(last_used_at, 0), ?)"
            )
            vals.append(float(meta["last_used_at"]))
        if not sets:
            return
        vals.extend([ns, memory_id])
        self._conn.execute(
            f"UPDATE memory_stats SET {', '.join(sets)} "
            "WHERE namespace = ? AND memory_id = ?",
            vals,
        )

    def _increment_fact_type_locked(
        self,
        ns: str,
        llm_core: str,
        fact_type: str,
        counters: Dict[str, int],
        tau: Optional[float] = None,
        tau_provided: bool = False,
    ) -> None:
        """Upsert-and-add for one fact-type row. Lock held; no commit."""
        row = self._conn.execute(
            "SELECT * FROM fact_type_stats "
            "WHERE namespace = ? AND llm_core = ? AND fact_type = ?",
            (ns, llm_core, fact_type),
        ).fetchone()

        set_tau = tau_provided or (tau is not None)

        if row is None:
            self._conn.execute(
                "INSERT INTO fact_type_stats "
                "(namespace, llm_core, fact_type, written, used, "
                " missed_due_to_reject, tau) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    ns, llm_core, fact_type,
                    int(counters.get("written", 0)),
                    int(counters.get("used", 0)),
                    int(counters.get("missed_due_to_reject", 0)),
                    tau if set_tau else None,
                ),
            )
            return

        sets = []
        vals: List[Any] = []
        for c in self._FACT_COUNTERS:
            d = int(counters.get(c, 0))
            if d:
                sets.append(f"{c} = {c} + ?")
                vals.append(d)
        if set_tau:
            sets.append("tau = ?")
            vals.append(tau)
        if not sets:
            return
        vals.extend([ns, llm_core, fact_type])
        self._conn.execute(
            f"UPDATE fact_type_stats SET {', '.join(sets)} "
            "WHERE namespace = ? AND llm_core = ? AND fact_type = ?",
            vals,
        )

    def _increment_pair_locked(
        self,
        ns: str,
        llm_core: str,
        sim_bin: int,
        counters: Dict[str, int],
    ) -> None:
        """Upsert-and-add for one pair-bin row. Lock held; no commit."""
        row = self._conn.execute(
            "SELECT * FROM pair_stats "
            "WHERE namespace = ? AND llm_core = ? AND sim_bin = ?",
            (ns, llm_core, int(sim_bin)),
        ).fetchone()

        if row is None:
            self._conn.execute(
                "INSERT INTO pair_stats "
                "(namespace, llm_core, sim_bin, pairs_co_injected, "
                " second_also_used) VALUES (?, ?, ?, ?, ?)",
                (
                    ns, llm_core, int(sim_bin),
                    int(counters.get("pairs_co_injected", 0)),
                    int(counters.get("second_also_used", 0)),
                ),
            )
            return

        sets = []
        vals: List[Any] = []
        for c in self._PAIR_COUNTERS:
            d = int(counters.get(c, 0))
            if d:
                sets.append(f"{c} = {c} + ?")
                vals.append(d)
        if not sets:
            return
        vals.extend([ns, llm_core, int(sim_bin)])
        self._conn.execute(
            f"UPDATE pair_stats SET {', '.join(sets)} "
            "WHERE namespace = ? AND llm_core = ? AND sim_bin = ?",
            vals,
        )

    # ------------------------------------------------------------------
    # Row → dataclass adapters
    # ------------------------------------------------------------------
    @staticmethod
    def _row_to_memory_stat(row: sqlite3.Row) -> MemoryStat:
        return MemoryStat(
            namespace=row["namespace"],
            memory_id=row["memory_id"],
            llm_core=row["llm_core"],
            fact_type=row["fact_type"],
            memory_type=row["memory_type"],
            written_trial_id=row["written_trial_id"],
            retrieved=row["retrieved"],
            injected=row["injected"],
            used=row["used"],
            missing_piece=row["missing_piece"],
            created_at=row["created_at"],
            last_used_at=row["last_used_at"],
            hot=row["hot"],
            tier=row["tier"],
            user_id=row["user_id"],
            idle_trials=row["idle_trials"],
            probation_payload=(
                json.loads(row["probation_payload"])
                if row["probation_payload"] else {}
            ),
        )

    @staticmethod
    def _row_to_shadow(row: sqlite3.Row) -> ShadowMemory:
        return ShadowMemory(
            namespace=row["namespace"],
            shadow_id=row["shadow_id"],
            run_id=row["run_id"],
            trial_id=row["trial_id"],
            user_id=row["user_id"],
            llm_core=row["llm_core"],
            memory_type=row["memory_type"],
            fact_type=row["fact_type"],
            text=row["text"],
            max_sim=row["max_sim"],
            threshold=row["threshold"],
            nearest_memory_id=row["nearest_memory_id"],
            reason=row["reason"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_fact_type_stat(row: sqlite3.Row) -> FactTypeStat:
        return FactTypeStat(
            namespace=row["namespace"],
            llm_core=row["llm_core"],
            fact_type=row["fact_type"],
            written=row["written"],
            used=row["used"],
            missed_due_to_reject=row["missed_due_to_reject"],
            tau=row["tau"],
        )

    @staticmethod
    def _row_to_pair_stat(row: sqlite3.Row) -> PairStat:
        return PairStat(
            namespace=row["namespace"],
            llm_core=row["llm_core"],
            sim_bin=row["sim_bin"],
            pairs_co_injected=row["pairs_co_injected"],
            second_also_used=row["second_also_used"],
        )

    @staticmethod
    def _row_to_skip_row(row: sqlite3.Row) -> SkipRow:
        return SkipRow(
            namespace=row["namespace"],
            trial_id=row["trial_id"],
            llm_core=row["llm_core"],
            features=json.loads(row["features"] or "{}"),
            label=row["label"],
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_snapshot(row: sqlite3.Row) -> GateParamSnapshot:
        return GateParamSnapshot(
            namespace=row["namespace"],
            snapshot_id=row["snapshot_id"],
            llm_core=row["llm_core"],
            params=json.loads(row["params"] or "{}"),
            batch_index=row["batch_index"],
            known_good=row["known_good"],
            guardrail_result=json.loads(row["guardrail_result"] or "{}"),
            created_at=row["created_at"],
        )

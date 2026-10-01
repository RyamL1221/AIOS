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
  per-memory value estimate and by the Subtask-18 merge/dedup pass.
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
SCHEMA_VERSION = 1

# Redundancy pair-similarity bin width (MiniLM cosine). A sim of 0.734
# lands in bin index int(0.734 / 0.02) = 36. Kept as a module constant
# so callers bin consistently and the doc/tool can reproduce it.
SIM_BIN_WIDTH = 0.02


class LearnerStoreError(RuntimeError):
    """Base error for the learner store."""


class SchemaVersionError(LearnerStoreError):
    """Raised when an existing DB's schema version is incompatible."""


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


class LearnerStore:
    """SQLite-backed learned-state store. Thread-safe, namespace-scoped.

    Every method is scoped to a single ``namespace`` (the default comes
    from the constructor). Pass ``namespace=...`` to a method to target a
    different one; the default namespace is used otherwise.
    """

    _MEMORY_COUNTERS = ("retrieved", "injected", "used", "missing_piece")
    _FACT_COUNTERS = ("written", "used", "missed_due_to_reject")
    _PAIR_COUNTERS = ("pairs_co_injected", "second_also_used")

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
        ``_migrate`` (a hook; no migrations exist at v1).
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
            # Migration hook. No migrations exist at v1; a future
            # version bump implements upgrade steps here and rewrites
            # the stored version. Tables are ensured either way.
            self._create_tables(cur)
            self._migrate(cur, stored, SCHEMA_VERSION)
            cur.execute(
                "UPDATE schema_version SET version = ? WHERE id = 1",
                (SCHEMA_VERSION,),
            )
            self._conn.commit()
            return

        # Version matches: ensure tables exist (idempotent) and move on.
        self._create_tables(cur)
        self._conn.commit()

    def _migrate(self, cur: sqlite3.Cursor, frm: int, to: int) -> None:
        """Upgrade schema from ``frm`` to ``to`` in place.

        Placeholder hook — no migrations exist at schema version 1. When
        the schema changes, add ordered, idempotent upgrade steps here
        (e.g. ``if frm < 2: cur.execute("ALTER TABLE ...")``).
        """
        # Intentionally empty at v1.
        return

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
            "  PRIMARY KEY (namespace, memory_id)"
            ")"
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
        """Merge several memories' stats into one (Subtask 18 dedup).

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
                for table in (
                    "memory_stats", "fact_type_stats", "pair_stats",
                    "skip_dataset", "gate_params",
                ):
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
            for table in (
                "memory_stats", "fact_type_stats", "pair_stats",
                "skip_dataset", "gate_params",
            ):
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
            for table in (
                "memory_stats", "fact_type_stats", "pair_stats",
                "skip_dataset", "gate_params",
            ):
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
        }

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

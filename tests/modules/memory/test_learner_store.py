"""Tests for the gate-learner sidecar store (Subtask 7).

Covers: create + reopen persistence, namespace isolation, every read +
write method, apply_episode rollback, concurrent increments summing to
exact totals, merge_memory_stats semantics, latest-known-good snapshot
selection, and schema-version-mismatch detection.

Runnable standalone (no pytest needed):
    .venv/bin/python tests/modules/memory/test_learner_store.py
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
import unittest

from aios.memory.learner import (
    LearnerStore,
    SchemaVersionError,
)
from aios.memory.learner.store import EpisodeDelta, SCHEMA_VERSION


class LearnerStorePersistenceTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp(prefix="learner_store_test_")
        self.path = os.path.join(self._dir, "gl.sqlite")

    def tearDown(self):
        import shutil

        shutil.rmtree(self._dir, ignore_errors=True)

    def test_create_reopen_persists(self):
        store = LearnerStore(self.path, namespace="ns")
        store.increment_memory_stats(
            "m1", retrieved=2, injected=1, llm_core="qwen",
            fact_type="profile", memory_type="profile",
            written_trial_id="t1",
        )
        store.append_snapshot("s1", params={"tau": 0.4}, batch_index=1)
        store.close()

        # Reopen a brand-new instance on the same file.
        store2 = LearnerStore(self.path, namespace="ns")
        try:
            ms = store2.get_memory_stats("m1")
            self.assertIsNotNone(ms)
            self.assertEqual(ms.retrieved, 2)
            self.assertEqual(ms.injected, 1)
            self.assertEqual(ms.llm_core, "qwen")
            self.assertEqual(ms.written_trial_id, "t1")
            snap = store2.latest_snapshot()
            self.assertEqual(snap.snapshot_id, "s1")
            self.assertEqual(snap.params, {"tau": 0.4})
        finally:
            store2.close()

    def test_namespace_isolation(self):
        store = LearnerStore(self.path, namespace="a")
        store.increment_memory_stats("m", retrieved=5)
        store.increment_memory_stats("m", retrieved=50, namespace="b")
        self.assertEqual(store.get_memory_stats("m").retrieved, 5)
        self.assertEqual(
            store.get_memory_stats("m", namespace="b").retrieved, 50
        )
        self.assertEqual(store.list_namespaces(), ["a", "b"])
        # Reset one namespace leaves the other intact.
        store.reset_namespace("a")
        self.assertIsNone(store.get_memory_stats("m", namespace="a"))
        self.assertEqual(
            store.get_memory_stats("m", namespace="b").retrieved, 50
        )
        store.close()


class LearnerStoreReadWriteTest(unittest.TestCase):
    def setUp(self):
        self.store = LearnerStore(":memory:", namespace="ns")

    def tearDown(self):
        self.store.close()

    def test_memory_increment_upsert_and_batch(self):
        self.store.increment_memory_stats("m1", retrieved=1)
        self.store.increment_memory_stats("m1", retrieved=2, used=1)
        self.store.increment_memory_stats("m2", injected=3)
        m1 = self.store.get_memory_stats("m1")
        self.assertEqual(m1.retrieved, 3)
        self.assertEqual(m1.used, 1)
        batch = self.store.get_memory_stats_batch(["m1", "m2", "nope"])
        self.assertEqual(set(batch), {"m1", "m2"})
        self.assertEqual(batch["m2"].injected, 3)
        self.assertEqual(self.store.get_memory_stats_batch([]), {})

    def test_last_used_at_keeps_max(self):
        self.store.increment_memory_stats("m", used=1, last_used_at=100.0)
        self.store.increment_memory_stats("m", used=1, last_used_at=50.0)
        self.assertEqual(self.store.get_memory_stats("m").last_used_at, 100.0)
        self.store.increment_memory_stats("m", used=1, last_used_at=200.0)
        self.assertEqual(self.store.get_memory_stats("m").last_used_at, 200.0)

    def test_set_memory_hot(self):
        self.store.increment_memory_stats("m", retrieved=1)
        self.store.set_memory_hot("m", 1)
        self.assertEqual(self.store.get_memory_stats("m").hot, 1)

    def test_fact_type_increment_and_tau(self):
        self.store.increment_fact_type_stats(
            "qwen", "profile", written=2, used=1
        )
        self.store.increment_fact_type_stats("qwen", "profile", written=3)
        ft = self.store.get_fact_type_stats("qwen", "profile")
        self.assertEqual(ft.written, 5)
        self.assertEqual(ft.used, 1)
        self.assertIsNone(ft.tau)
        self.store.set_fact_type_tau("qwen", "profile", 0.72)
        self.assertAlmostEqual(
            self.store.get_fact_type_stats("qwen", "profile").tau, 0.72
        )
        # tau can be cleared back to None.
        self.store.set_fact_type_tau("qwen", "profile", None)
        self.assertIsNone(
            self.store.get_fact_type_stats("qwen", "profile").tau
        )

    def test_pair_stats_and_sim_bin(self):
        self.assertEqual(self.store.sim_bin(0.734), 36)
        self.assertEqual(self.store.sim_bin(-0.1), 0)
        b = self.store.sim_bin(0.5)
        self.store.increment_pair_stats(
            "qwen", b, pairs_co_injected=2, second_also_used=1
        )
        self.store.increment_pair_stats("qwen", b, pairs_co_injected=3)
        ps = self.store.get_pair_stats("qwen", b)
        self.assertEqual(ps.pairs_co_injected, 5)
        self.assertEqual(ps.second_also_used, 1)
        self.assertIsNone(self.store.get_pair_stats("qwen", 99))

    def test_skip_dataset_append_and_iter(self):
        self.store.append_skip_row(
            "t1", llm_core="q", features={"x": 1}, label=1, created_at=1.0
        )
        self.store.append_skip_row(
            "t2", llm_core="q", features={"y": 2}, label=0, created_at=2.0
        )
        rows = list(self.store.iter_skip_dataset())
        self.assertEqual([r.trial_id for r in rows], ["t1", "t2"])
        self.assertEqual(rows[0].features, {"x": 1})
        self.assertEqual(rows[0].label, 1)
        # Re-appending the same trial_id overwrites (idempotent).
        self.store.append_skip_row(
            "t1", features={"x": 9}, label=0, created_at=1.0
        )
        rows = {r.trial_id: r for r in self.store.iter_skip_dataset()}
        self.assertEqual(rows["t1"].features, {"x": 9})
        self.assertEqual(rows["t1"].label, 0)

    def test_snapshots_and_known_good_selection(self):
        self.assertIsNone(self.store.latest_snapshot())
        self.assertIsNone(self.store.latest_known_good_snapshot())
        self.store.append_snapshot(
            "s1", params={"v": 1}, known_good=1, created_at=10.0
        )
        self.store.append_snapshot(
            "s2", params={"v": 2}, known_good=0, created_at=20.0
        )
        self.store.append_snapshot(
            "s3", params={"v": 3}, known_good=0, created_at=30.0
        )
        # Latest overall is s3; latest known-good is s1.
        self.assertEqual(self.store.latest_snapshot().snapshot_id, "s3")
        self.assertEqual(
            self.store.latest_known_good_snapshot().snapshot_id, "s1"
        )
        # A newer known-good supersedes the old one.
        self.store.append_snapshot(
            "s4", params={"v": 4}, known_good=1, created_at=40.0
        )
        self.assertEqual(
            self.store.latest_known_good_snapshot().snapshot_id, "s4"
        )

    def test_delete_memory_stats(self):
        self.store.increment_memory_stats("a", retrieved=1)
        self.store.increment_memory_stats("b", retrieved=1)
        removed = self.store.delete_memory_stats(["a", "missing"])
        self.assertEqual(removed, 1)
        self.assertIsNone(self.store.get_memory_stats("a"))
        self.assertIsNotNone(self.store.get_memory_stats("b"))
        self.assertEqual(self.store.delete_memory_stats([]), 0)

    def test_namespace_summary(self):
        self.store.increment_memory_stats("m", retrieved=1)
        self.store.append_snapshot("s", params={}, created_at=5.0)
        summary = self.store.namespace_summary()
        self.assertEqual(summary["namespace"], "ns")
        self.assertEqual(summary["row_counts"]["memory_stats"], 1)
        self.assertEqual(summary["row_counts"]["gate_params"], 1)
        self.assertEqual(summary["latest_snapshot"].snapshot_id, "s")


class LearnerStoreEpisodeTest(unittest.TestCase):
    def setUp(self):
        self.store = LearnerStore(":memory:", namespace="ns")

    def tearDown(self):
        self.store.close()

    def test_apply_episode_applies_all(self):
        self.store.increment_memory_stats("m1", retrieved=1)
        delta = EpisodeDelta(
            memory_increments={
                "m1": {"used": 2}, "m2": {"retrieved": 1, "injected": 1}
            },
            memory_meta={"m2": {"llm_core": "q", "fact_type": "profile"}},
            fact_type_increments={("q", "profile"): {"written": 1, "used": 1}},
            pair_increments={("q", 5): {"pairs_co_injected": 3}},
            memory_last_used_at={"m1": 123.0},
        )
        self.store.apply_episode(delta)
        self.assertEqual(self.store.get_memory_stats("m1").used, 2)
        self.assertEqual(self.store.get_memory_stats("m1").last_used_at, 123.0)
        m2 = self.store.get_memory_stats("m2")
        self.assertEqual(m2.retrieved, 1)
        self.assertEqual(m2.llm_core, "q")
        self.assertEqual(
            self.store.get_fact_type_stats("q", "profile").written, 1
        )
        self.assertEqual(
            self.store.get_pair_stats("q", 5).pairs_co_injected, 3
        )

    def test_apply_episode_rollback_on_error(self):
        # Seed a known baseline.
        self.store.increment_memory_stats("m1", retrieved=1)
        self.store.increment_fact_type_stats("q", "profile", written=1)

        # Force an exception midway through apply_episode by making the
        # pair-increment step raise. Nothing from this episode must land.
        orig = self.store._increment_pair_locked

        def boom(*a, **k):
            raise RuntimeError("mid-transaction failure")

        self.store._increment_pair_locked = boom
        delta = EpisodeDelta(
            memory_increments={"m1": {"retrieved": 100}},
            fact_type_increments={("q", "profile"): {"written": 100}},
            pair_increments={("q", 5): {"pairs_co_injected": 1}},
        )
        with self.assertRaises(RuntimeError):
            self.store.apply_episode(delta)
        self.store._increment_pair_locked = orig

        # Baseline untouched — the whole batch rolled back.
        self.assertEqual(self.store.get_memory_stats("m1").retrieved, 1)
        self.assertEqual(
            self.store.get_fact_type_stats("q", "profile").written, 1
        )
        # The new memory/pair rows the episode would have created are absent.
        self.assertIsNone(self.store.get_pair_stats("q", 5))


class LearnerStoreMergeTest(unittest.TestCase):
    def setUp(self):
        self.store = LearnerStore(":memory:", namespace="ns")

    def tearDown(self):
        self.store.close()

    def test_merge_semantics(self):
        # Two sources + a dest, with distinct created_at / last_used_at.
        self.store.increment_memory_stats(
            "a", retrieved=2, used=1, llm_core="q", fact_type="profile",
            last_used_at=100.0,
        )
        self.store.increment_memory_stats(
            "b", retrieved=3, injected=1, last_used_at=300.0, hot=1
        )
        self.store.increment_memory_stats(
            "dest", retrieved=1, used=1, llm_core="q-dest",
            fact_type="task", last_used_at=200.0,
        )
        # Capture created_at values to assert the earliest is kept.
        a_created = self.store.get_memory_stats("a").created_at
        dest_created = self.store.get_memory_stats("dest").created_at
        earliest = min(
            a_created,
            self.store.get_memory_stats("b").created_at,
            dest_created,
        )

        self.store.merge_memory_stats(["a", "b"], "dest")

        merged = self.store.get_memory_stats("dest")
        # Counters summed across a + b + dest.
        self.assertEqual(merged.retrieved, 2 + 3 + 1)
        self.assertEqual(merged.used, 1 + 0 + 1)
        self.assertEqual(merged.injected, 0 + 1 + 0)
        # Earliest created_at kept, latest last_used_at kept.
        self.assertEqual(merged.created_at, earliest)
        self.assertEqual(merged.last_used_at, 300.0)
        # hot OR'd across the set.
        self.assertEqual(merged.hot, 1)
        # dest's own static fields preserved.
        self.assertEqual(merged.llm_core, "q-dest")
        self.assertEqual(merged.fact_type, "task")
        # Sources removed.
        self.assertIsNone(self.store.get_memory_stats("a"))
        self.assertIsNone(self.store.get_memory_stats("b"))

    def test_merge_creates_dest_from_source_when_absent(self):
        self.store.increment_memory_stats(
            "a", retrieved=4, llm_core="q", fact_type="profile"
        )
        # dest does not exist yet.
        self.store.merge_memory_stats(["a"], "dest")
        merged = self.store.get_memory_stats("dest")
        self.assertIsNotNone(merged)
        self.assertEqual(merged.retrieved, 4)
        # dest inherits the source's static fields.
        self.assertEqual(merged.llm_core, "q")
        self.assertEqual(merged.fact_type, "profile")
        self.assertIsNone(self.store.get_memory_stats("a"))


class LearnerStoreConcurrencyTest(unittest.TestCase):
    def test_concurrent_increments_exact_totals(self):
        # A file-backed store (not :memory:) exercises the real WAL +
        # shared-connection + RLock path under thread contention.
        d = tempfile.mkdtemp(prefix="learner_conc_")
        path = os.path.join(d, "gl.sqlite")
        store = LearnerStore(path, namespace="ns")
        try:
            n_threads = 8
            per_thread = 500

            def worker():
                for _ in range(per_thread):
                    store.increment_memory_stats("shared", retrieved=1)
                    store.increment_fact_type_stats(
                        "q", "profile", written=1
                    )

            threads = [
                threading.Thread(target=worker) for _ in range(n_threads)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            expected = n_threads * per_thread
            self.assertEqual(
                store.get_memory_stats("shared").retrieved, expected
            )
            self.assertEqual(
                store.get_fact_type_stats("q", "profile").written, expected
            )
        finally:
            store.close()
            import shutil

            shutil.rmtree(d, ignore_errors=True)


class LearnerStoreSchemaVersionTest(unittest.TestCase):
    def test_schema_version_mismatch_detected(self):
        d = tempfile.mkdtemp(prefix="learner_schema_")
        path = os.path.join(d, "gl.sqlite")
        try:
            LearnerStore(path).close()
            # Tamper: bump the stored version above what the code supports.
            conn = sqlite3.connect(path)
            conn.execute(
                "UPDATE schema_version SET version = ?",
                (SCHEMA_VERSION + 5,),
            )
            conn.commit()
            conn.close()

            with self.assertRaises(SchemaVersionError) as ctx:
                LearnerStore(path)
            # The error names both versions for a clear diagnostic.
            msg = str(ctx.exception)
            self.assertIn(str(SCHEMA_VERSION + 5), msg)
            self.assertIn(str(SCHEMA_VERSION), msg)
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

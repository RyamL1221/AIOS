"""Tests for the write-path tiers (Subtask 12): config validation, fact
typing on write events, the shadow store (incl. the v1 -> v2 sidecar
migration), the probation tier and its promote / expire lifecycle, the
``write_tiers`` episode invariant, and the unchanged defaults.

Drives ``MemoryManager.address_request`` with a provider double, a real
``EpisodeLogger`` and a real ``LearnerStore``.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_write_tiers.py
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
from collections import OrderedDict

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.memory.apis import MemoryQuery, MemoryResponse  # noqa: E402

from aios.memory.learner.attribution import attribute_misses  # noqa: E402
from aios.memory.learner.episodes import EpisodeLogger  # noqa: E402
from aios.memory.learner.store import (  # noqa: E402
    LearnerStore, SCHEMA_VERSION,
)
from aios.memory.learner.write_tiers import (  # noqa: E402
    WriteTierSubscriber, WriteTiersConfig, WriteTiersConfigError,
)
from aios.memory.manager import MemoryManager  # noqa: E402
from aios.memory.write_barrier import MemoryWriteBarrier  # noqa: E402
from aios.syscall.memory import MemorySyscall  # noqa: E402
from scripts.episodes import fold_run  # noqa: E402

_V1_FIXTURE = os.path.join(_HERE, "_fixtures", "learner_store_v1.sqlite")

PROFILE = ('{"user_name": "Emily Chen", "preferred_tools": ["Git", "Jira"], '
           '"preferred_language": "Python", "response_style": "casual"}')
PROFILE_RUST = PROFILE.replace("Python", "Rust")

_STATIC_CFG = {
    "enabled": True,
    "novelty_threshold": {"default": 0.7, "overrides": []},
    "similarity_threshold": {"default": 0.5, "overrides": []},
    "redundancy_threshold": {"default": 0.8, "overrides": []},
}


class FakeProvider:
    """Provider double: a dict store, a scripted novelty probe, and the
    two per-user operations the probation lifecycle uses."""

    def __init__(self):
        self.store = OrderedDict()   # memory_id -> {content, metadata}
        self.probe_results = []      # what the next novelty probe returns
        self.probe_calls = 0

    def add_memory(self, note):
        self.store[note.id] = {"content": note.content,
                               "metadata": dict(note.metadata or {})}
        return MemoryResponse(success=True, memory_id=note.id)

    def retrieve_memory(self, query):
        self.probe_calls += 1
        return MemoryResponse(success=True,
                              search_results=list(self.probe_results))

    def retrieve_memory_raw(self, query):
        return []

    def remove_memory(self, memory_id):
        return MemoryResponse(success=False, error="wrong collection")

    def delete_user_memory(self, memory_id, user_id):
        return self.store.pop(memory_id, None) is not None

    def set_user_memory_metadata(self, memory_id, user_id, updates):
        if memory_id not in self.store:
            return False
        self.store[memory_id]["metadata"].update(updates)
        return True


def _probe(sim, memory_id="near1", content=PROFILE, memory_type="profile"):
    return {"memory_id": memory_id, "content": content, "similarity": sim,
            "metadata": {"memory_type": memory_type}}


def _add(content, memory_id, user_id="u", memory_type="profile",
         trial_id="0", run_id="r"):
    q = MemoryQuery(
        operation_type="add_memory",
        params={"content": content, "memory_id": memory_id,
                "metadata": {"user_id": user_id, "memory_type": memory_type,
                             "trial_id": trial_id, "run_id": run_id,
                             "llm_core": "qwen2.5:7b"}},
    )
    return MemorySyscall("ProfileAgent", q)


class _Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="write_tiers_")
        self.el = EpisodeLogger(directory=self.dir, enabled=True)
        self.store = LearnerStore(os.path.join(self.dir, "gl.sqlite"))
        self.provider = FakeProvider()

    def tearDown(self):
        self.el.close()
        self.store.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def _manager(self, mode="static", tiers=None, wire=True, native=False):
        """A MemoryManager without ConfigManager / the provider factory,
        with write tiers attached the way the kernel attaches them."""
        from aios.memory.gating import NonePolicy, StaticPolicy
        m = MemoryManager.__new__(MemoryManager)
        m.log_mode = "console"
        m._known_user_ids = OrderedDict()
        m.provider = self.provider
        m.barrier = MemoryWriteBarrier(config={"enabled": False})
        m._latest_llm_core = "qwen2.5:7b"
        m._pending_reward_decisions = {}
        m._gate_trace_enabled = False
        m._mem0_native_mode = native
        m._llm_core_warned_users = set()
        if mode == "linucb":
            from aios.memory.gating import LinUCBPolicy
            m.gate_policy = LinUCBPolicy({"enabled": True, "alpha": 1.0})
        else:
            m.gate_policy = (StaticPolicy(dict(_STATIC_CFG))
                             if mode == "static" else NonePolicy())
        m._gate_policy_mode = mode
        m._episode_logger = self.el
        cfg = WriteTiersConfig.from_config({"write_tiers": tiers or {}})
        m._write_tiers = cfg
        m._write_tier_tls = threading.local()
        m._last_admitted_text = OrderedDict()
        m._shadow_store_wired = False
        if wire:
            self.sub = WriteTierSubscriber(
                self.el, self.store, cfg, memory_ops=m)
            self.el.subscribe(self.sub.on_event)
            m._shadow_store_wired = cfg.shadow
        return m

    def _events(self, run_id="r", kind=None):
        path = os.path.join(self.dir, f"{run_id}.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            rows = [json.loads(line) for line in fh if line.strip()]
        return [r for r in rows if kind is None or r["event"] == kind]

    def _usage(self, memory_id, used, trial_id="1"):
        self.el.log_usage(
            run_id="r", trial_id=trial_id, user_id="u",
            llm_core="qwen2.5:7b",
            labels=[{"memory_id": memory_id, "semantic": 0.0,
                     "lexical": 0.0, "used": used}],
            semantic_threshold=0.7, lexical_threshold=0.35,
            labeler_version="t")

    def _reward(self, trial_id, retrieved=()):
        self.el.log_retrieval(
            run_id="r", trial_id=trial_id, user_id="u",
            llm_core="qwen2.5:7b", query_tokens=1,
            candidates=[{"id": i, "score": 0.5, "raw_cosine": None,
                         "text": ""} for i in retrieved],
            kept_ids=[], threshold=0.5)
        self.el.log_reward(run_id="r", trial_id=trial_id, user_id="u",
                           llm_core="qwen2.5:7b", reward_value=3.0)


# --------------------------------------------------------------------------
class ConfigTest(unittest.TestCase):
    def test_defaults_when_block_absent(self):
        cfg = WriteTiersConfig.from_config({})
        self.assertEqual(
            (cfg.fact_typing, cfg.shadow, cfg.probation_band,
             cfg.exact_duplicate_sim, cfg.probation_max_injections,
             cfg.probation_max_trials, cfg.shadow_cap_per_user),
            (True, True, 0.0, 0.999, 3, 10, 500))
        self.assertFalse(cfg.probation_enabled)
        self.assertEqual(WriteTiersConfig.from_config(None), cfg)

    def test_example_config_matches_the_defaults(self):
        import yaml
        with open(os.path.join(_ROOT, "aios", "config",
                               "config.yaml.example")) as fh:
            memory = yaml.safe_load(fh)["memory"]
        self.assertIn("write_tiers", memory)
        self.assertEqual(WriteTiersConfig.from_config(memory),
                         WriteTiersConfig())

    def test_invalid_values_fail_naming_the_key(self):
        bad = {
            "probation_band": -0.1,
            "exact_duplicate_sim": 0,
            "probation_max_injections": 0,
            "probation_max_trials": 2.5,
            "shadow_cap_per_user": -1,
            "fact_typing": "yes",
            "shadow": 1,
        }
        for key, value in bad.items():
            with self.assertRaises(WriteTiersConfigError) as ctx:
                WriteTiersConfig.from_config({"write_tiers": {key: value}})
            self.assertIn(f"memory.write_tiers.{key}", str(ctx.exception))
        for value in (1.02, "0.9", True):
            with self.assertRaises(WriteTiersConfigError):
                WriteTiersConfig.from_config(
                    {"write_tiers": {"exact_duplicate_sim": value}})
        WriteTiersConfig.from_config(
            {"write_tiers": {"exact_duplicate_sim": 1.01}})

    def test_unknown_key_and_non_mapping_fail(self):
        with self.assertRaises(WriteTiersConfigError) as ctx:
            WriteTiersConfig.from_config({"write_tiers": {"probation": 1}})
        self.assertIn("probation", str(ctx.exception))
        with self.assertRaises(WriteTiersConfigError):
            WriteTiersConfig.from_config({"write_tiers": [1]})

    def test_all_problems_reported_together(self):
        with self.assertRaises(WriteTiersConfigError) as ctx:
            WriteTiersConfig.from_config({"write_tiers": {
                "probation_band": -1, "shadow_cap_per_user": 0}})
        msg = str(ctx.exception)
        self.assertIn("probation_band", msg)
        self.assertIn("shadow_cap_per_user", msg)

    def test_band_boundaries(self):
        cfg = WriteTiersConfig(probation_band=0.2)
        self.assertTrue(cfg.in_probation_band(0.7, 0.7))     # T itself
        self.assertTrue(cfg.in_probation_band(0.89, 0.7))
        self.assertFalse(cfg.in_probation_band(0.9, 0.7))    # T + band
        self.assertFalse(cfg.in_probation_band(0.69, 0.7))   # below T
        self.assertFalse(cfg.in_probation_band(None, 0.7))
        self.assertFalse(cfg.in_probation_band(0.8, None))
        wide = WriteTiersConfig(probation_band=1.0)
        self.assertTrue(wide.in_probation_band(0.998, 0.7))
        self.assertFalse(wide.in_probation_band(0.999, 0.7))  # duplicate
        self.assertFalse(WriteTiersConfig().in_probation_band(0.7, 0.7))


# --------------------------------------------------------------------------
class FactTypingOnWriteEventsTest(_Base):
    def test_probe_nearest_same_type_text_is_used(self):
        m = self._manager()
        # Nearest overall is a conversation; the profile is second.
        self.provider.probe_results = [
            _probe(0.5, "conv1", "User: hi\nAssistant: hello",
                   "conversation"),
            _probe(0.4, "prof1", PROFILE, "profile"),
        ]
        m.address_request(_add(PROFILE_RUST, "m1"))
        [w] = self._events(kind="write")
        self.assertEqual(w["decision"], "admit")
        self.assertEqual(w["fact_type"], "profile:preferred_language")
        self.assertEqual(w["fields_changed"], ["preferred_language"])
        self.assertEqual(w["nearest_memory_id"], "conv1")
        self.assertEqual(w["tier"], "active")
        self.assertEqual(self.provider.probe_calls, 1)  # no extra call

    def test_no_probe_falls_back_to_last_admitted_write(self):
        m = self._manager(mode="none")
        m.address_request(_add(PROFILE, "m1"))
        m.address_request(_add(PROFILE, "m2"))
        m.address_request(_add(PROFILE_RUST, "m3"))
        m.address_request(_add(PROFILE, "m4", user_id="other"))
        types = [w["fact_type"] for w in self._events(kind="write")]
        self.assertEqual(types, ["profile:new", "profile:unchanged",
                                 "profile:preferred_language",
                                 "profile:new"])
        self.assertEqual(self.provider.probe_calls, 0)

    def test_rejects_are_typed_and_do_not_feed_the_cache(self):
        m = self._manager()
        self.provider.probe_results = [_probe(0.95)]
        m.address_request(_add(PROFILE, "m1"))
        [w] = self._events(kind="write")
        self.assertEqual(w["decision"], "reject")
        self.assertEqual(w["fact_type"], "profile:unchanged")
        self.assertIsNone(w["tier"])
        self.assertEqual(len(m._last_admitted_text), 0)

    def test_fact_typing_off(self):
        m = self._manager(tiers={"fact_typing": False})
        m.address_request(_add(PROFILE, "m1"))
        [w] = self._events(kind="write")
        self.assertIsNone(w["fact_type"])
        self.assertEqual(w["tier"], "active")

    def test_manager_without_write_tiers_still_writes(self):
        # A __new__-built manager (golden harness) has no tier attributes.
        m = self._manager()
        for attr in ("_write_tiers", "_write_tier_tls",
                     "_last_admitted_text", "_shadow_store_wired"):
            delattr(m, attr)
        self.provider.probe_results = [_probe(0.95)]
        m.address_request(_add(PROFILE, "m1"))
        self.provider.probe_results = []
        m.address_request(_add(PROFILE, "m2"))
        w1, w2 = self._events(kind="write")
        self.assertEqual((w1["decision"], w2["decision"]),
                         ("reject", "admit"))
        for w in (w1, w2):
            self.assertIsNone(w["fact_type"])
            self.assertIsNone(w["shadow_id"])


# --------------------------------------------------------------------------
class ShadowStoreTest(_Base):
    def test_reject_writes_a_shadow_row_and_nothing_to_the_store(self):
        m = self._manager()
        self.provider.probe_results = [_probe(0.95, "near1")]
        resp = m.address_request(_add(PROFILE_RUST, "m1", trial_id="3"))
        self.assertIsNone(resp.memory_id)
        self.assertEqual(self.provider.store, {})
        [w] = self._events(kind="write")
        self.assertEqual(w["decision"], "reject")
        self.assertTrue(w["shadow_id"])
        row = self.store.get_shadow(w["shadow_id"])
        self.assertIsNotNone(row)
        self.assertEqual(row.reason, "rejected")
        self.assertEqual(row.text, PROFILE_RUST)
        self.assertEqual((row.run_id, row.trial_id, row.user_id),
                         ("r", "3", "u"))
        self.assertEqual((row.memory_type, row.fact_type),
                         ("profile", "profile:preferred_language"))
        self.assertAlmostEqual(row.max_sim, 0.95)
        self.assertAlmostEqual(row.threshold, 0.7)
        self.assertEqual(row.nearest_memory_id, "near1")
        self.assertEqual(row.llm_core, "qwen2.5:7b")

    def test_admit_writes_no_shadow_row(self):
        m = self._manager()
        self.provider.probe_results = [_probe(0.2)]
        m.address_request(_add(PROFILE, "m1"))
        [w] = self._events(kind="write")
        self.assertIsNone(w["shadow_id"])
        self.assertEqual(self.store.list_shadow(), [])

    def test_shadow_off_or_unwired_gives_no_shadow_id(self):
        for kwargs in ({"tiers": {"shadow": False}}, {"wire": False}):
            m = self._manager(**kwargs)
            self.provider.probe_results = [_probe(0.95)]
            m.address_request(_add(PROFILE, "m1", run_id="r2"))
            w = self._events("r2", kind="write")[-1]
            self.assertEqual(w["decision"], "reject")
            self.assertIsNone(w["shadow_id"])
        self.assertEqual(self.store.list_shadow(), [])

    def test_cap_per_user_drops_oldest_first(self):
        m = self._manager(tiers={"shadow_cap_per_user": 3})
        self.provider.probe_results = [_probe(0.95)]
        for i in range(5):
            m.address_request(_add(f"text {i}", f"m{i}", memory_type="note"))
        m.address_request(_add("other user", "mx", user_id="v",
                               memory_type="note"))
        self.assertEqual([r.text for r in self.store.list_shadow("u")],
                         ["text 2", "text 3", "text 4"])
        self.assertEqual(len(self.store.list_shadow("v")), 1)

    def test_store_cap_and_counts_directly(self):
        for i in range(4):
            dropped = self.store.add_shadow(
                f"s{i}", user_id="u", text=str(i), memory_type="profile",
                cap_per_user=2, created_at=float(i))
        self.assertEqual(dropped, 1)
        self.store.add_shadow("e1", user_id="u", text="x",
                              memory_type="task_context",
                              reason="probation_expired")
        self.assertEqual(
            self.store.shadow_counts(),
            {"probation_expired": {"task_context": 1},
             "rejected": {"profile": 2}})
        with self.assertRaises(Exception):
            self.store.add_shadow("bad", reason="other")

    def test_attribution_reports_the_shadow_id(self):
        m = self._manager()
        self.provider.probe_results = [_probe(0.95)]
        m.address_request(_add(PROFILE_RUST, "m1"))
        [w] = self._events(kind="write")
        fact = {"fact_id": "f", "category": "profile_language",
                "text": "The user's preferred programming language is "
                        "Rust.", "value": "Rust"}
        [att] = attribute_misses(
            [w], [], [fact], scorer=lambda a, b: (0.0, 0.0),
            semantic_threshold=0.7, lexical_threshold=0.35)
        self.assertEqual(att.attribution, "write_gate")
        self.assertEqual(att.matched_memory_id, f"shadow:{w['shadow_id']}")
        # A reject with no shadow row keeps the null id.
        [att] = attribute_misses(
            [dict(w, shadow_id=None)], [], [fact],
            scorer=lambda a, b: (0.0, 0.0),
            semantic_threshold=0.7, lexical_threshold=0.35)
        self.assertEqual(att.attribution, "write_gate")
        self.assertIsNone(att.matched_memory_id)


class MigrationTest(unittest.TestCase):
    """A REAL v1 sidecar (written by the Subtask-7 store code) is
    upgraded to v2 in place when opened."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="store_migrate_")
        self.path = os.path.join(self.dir, "gl.sqlite")
        shutil.copy(_V1_FIXTURE, self.path)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _raw(self, sql):
        conn = sqlite3.connect(self.path)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def test_fixture_is_really_v1(self):
        self.assertEqual(self._raw("SELECT version FROM schema_version"),
                         [(1,)])
        columns = [r[1] for r in self._raw("PRAGMA table_info(memory_stats)")]
        self.assertNotIn("tier", columns)
        tables = [r[0] for r in self._raw(
            "SELECT name FROM sqlite_master WHERE type='table'")]
        self.assertNotIn("shadow_memories", tables)

    def test_v1_is_upgraded_in_place_keeping_its_rows(self):
        self.assertEqual(SCHEMA_VERSION, 2)
        store = LearnerStore(self.path)
        try:
            a = store.get_memory_stats("mem-a")
            self.assertEqual((a.retrieved, a.injected, a.used), (3, 2, 1))
            self.assertEqual((a.fact_type, a.written_trial_id),
                             ("profile", "0"))
            # New columns exist with their defaults on old rows.
            self.assertEqual((a.tier, a.user_id, a.idle_trials,
                              a.probation_payload), ("", "", 0, {}))
            self.assertEqual(
                store.get_memory_stats("mem-x", namespace="exp1").injected,
                5)
            self.assertAlmostEqual(
                store.get_fact_type_stats("qwen2.5:7b", "profile").tau, 0.6)
            self.assertEqual(store.latest_snapshot().snapshot_id, "snap-1")
            self.assertEqual(len(list(store.iter_skip_dataset())), 1)
            # The new table and the new lifecycle fields work.
            store.add_shadow("s1", user_id="u", text="t")
            store.register_probation("mem-b", user_id="u",
                                     payload={"text": "t"})
            self.assertEqual(store.get_shadow("s1").text, "t")
            self.assertEqual(
                [s.memory_id for s in store.list_probation("u")], ["mem-b"])
            # mem-b's v1 counters survived becoming a probation row.
            self.assertEqual(store.get_memory_stats("mem-b").retrieved, 1)
        finally:
            store.close()
        self.assertEqual(self._raw("SELECT version FROM schema_version"),
                         [(2,)])
        # Re-opening an already-migrated file is a no-op.
        store = LearnerStore(self.path)
        try:
            self.assertEqual(store.get_shadow("s1").text, "t")
            self.assertEqual(store.get_memory_stats("mem-a").retrieved, 3)
        finally:
            store.close()

    def test_summarize_shows_shadow_counts(self):
        import io
        from contextlib import redirect_stdout
        from scripts import learner_store as cli
        store = LearnerStore(self.path)
        store.add_shadow("s1", user_id="u", text="t", memory_type="profile")
        store.add_shadow("s2", user_id="u", text="t",
                         memory_type="task_context",
                         reason="probation_expired")
        store.close()
        buf = io.StringIO()
        argv, sys.argv = sys.argv, [
            "learner_store.py", "--path", self.path, "summarize",
            "--namespace", "default"]
        try:
            with redirect_stdout(buf):
                self.assertEqual(cli.main(), 0)
        finally:
            sys.argv = argv
        out = buf.getvalue()
        self.assertIn("shadow_memories", out)
        self.assertRegex(out, r"rejected\s*: 1")
        self.assertRegex(out, r"probation_expired\s*: 1")
        self.assertRegex(out, r"task_context\s*: 1")


# --------------------------------------------------------------------------
if __name__ == "__main__":
    unittest.main(verbosity=2)

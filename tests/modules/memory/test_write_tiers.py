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
from scripts import check_episodes  # noqa: E402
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

    def _reward(self, trial_id, retrieved=(), kept=(), injected=()):
        """Close one trial for user ``u``: ``retrieved`` ids were
        retrieval candidates, ``kept`` survived the similarity gate,
        ``injected`` reached the prompt."""
        self.el.log_retrieval(
            run_id="r", trial_id=trial_id, user_id="u",
            llm_core="qwen2.5:7b", query_tokens=1,
            candidates=[{"id": i, "score": 0.5, "raw_cosine": None,
                         "text": ""} for i in (*retrieved, *kept)],
            kept_ids=list(kept), threshold=0.5)
        if injected:
            self.el.log_injection(
                run_id="r", trial_id=trial_id, user_id="u",
                llm_core="qwen2.5:7b",
                injected=[{"id": i, "text": ""} for i in injected],
                redundancy_drops=None, redundancy_pairwise=None,
                memory_block_text="", memory_block_tokens=0)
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
        # v1 -> v2 -> v3 (current): the whole migration chain runs.
        self.assertEqual(SCHEMA_VERSION, 3)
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
                         [(SCHEMA_VERSION,)])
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
class ProbationAdmitTest(_Base):
    BAND = {"probation_band": 0.2}

    def _write(self, m, sim, memory_id="m1"):
        self.provider.probe_results = [_probe(sim)]
        resp = m.address_request(_add(PROFILE_RUST, memory_id))
        return resp, self._events(kind="write")[-1]

    def test_near_miss_is_admitted_on_probation(self):
        m = self._manager(tiers=self.BAND)
        resp, w = self._write(m, 0.8)          # T=0.7 <= 0.8 < 0.9
        self.assertEqual(resp.memory_id, "m1")
        self.assertEqual(self.provider.store["m1"]["metadata"]["tier"],
                         "probation")
        self.assertEqual((w["decision"], w["tier"]), ("admit", "probation"))
        self.assertIsNone(w["shadow_id"])
        [stat] = self.store.list_probation("u")
        self.assertEqual(stat.memory_id, "m1")
        self.assertEqual(stat.probation_payload["text"], PROFILE_RUST)
        self.assertAlmostEqual(stat.probation_payload["max_sim"], 0.8)

    def test_above_the_band_is_still_rejected(self):
        m = self._manager(tiers=self.BAND)
        resp, w = self._write(m, 0.9)
        self.assertIsNone(resp.memory_id)
        self.assertEqual(w["decision"], "reject")
        self.assertTrue(w["shadow_id"])

    def test_exact_duplicate_is_rejected_even_inside_the_band(self):
        m = self._manager(tiers={"probation_band": 0.5})
        resp, w = self._write(m, 0.9995)       # < T + band, >= 0.999
        self.assertIsNone(resp.memory_id)
        self.assertEqual(w["decision"], "reject")
        resp, w = self._write(m, 0.998, "m2")  # just under the duplicate
        self.assertEqual(w["tier"], "probation")

    def test_below_threshold_is_an_ordinary_active_admit(self):
        m = self._manager(tiers=self.BAND)
        resp, w = self._write(m, 0.3)
        self.assertEqual((w["decision"], w["tier"]), ("admit", "active"))
        self.assertNotIn("tier", self.provider.store["m1"]["metadata"])
        self.assertEqual(self.store.list_probation("u"), [])

    def test_no_probation_without_a_novelty_probe(self):
        # none: gates off. native: gates bypassed. Neither probes, so a
        # band has nothing to act on and every write is a plain admit.
        for kwargs in ({"mode": "none"}, {"mode": "static", "native": True}):
            self.provider.store.clear()
            m = self._manager(tiers={"probation_band": 0.5}, **kwargs)
            resp, w = self._write(m, 0.8)
            self.assertEqual((w["decision"], w["tier"]), ("admit", "active"))
            self.assertIsNone(w["max_sim"])
            self.assertNotIn("tier", self.provider.store["m1"]["metadata"])
        self.assertEqual(self.store.list_probation("u"), [])

    def test_band_zero_gives_the_pre_change_decisions(self):
        """Default config: admit iff max_sim < T, exactly as before."""
        m = self._manager()
        sims = [0.0, 0.3, 0.6999, 0.7, 0.75, 0.9, 0.9985, 0.999, 1.0]
        got = []
        for i, sim in enumerate(sims):
            _, w = self._write(m, sim, f"m{i}")
            got.append(w["decision"])
            self.assertNotEqual(w["tier"], "probation")
        self.assertEqual(
            got, ["admit" if s < 0.7 else "reject" for s in sims])
        self.assertEqual(self.store.list_probation(), [])
        for entry in self.provider.store.values():
            self.assertNotIn("tier", entry["metadata"])


class ProbationUnderLinUCBTest(_Base):
    """Probation is restricted to static (and the future learner) mode.

    Under linucb the novelty decision for a near-miss is a REJECT. If
    the write were admitted on probation anyway, the arm would lose its
    reject reward and the reject would be recorded under the memory id
    as a non-decisive admit. So a band > 0 is ignored there.
    """
    BAND = {"probation_band": 0.2}

    def _linucb(self, threshold=0.68):
        m = self._manager(mode="linucb", tiers=self.BAND)
        pm = m.gate_policy.policy
        arm = pm.ACTION_SPACES["novelty_threshold"].index(threshold)
        real = pm.select_threshold

        def fixed(bandit_name, llm_core, task_type):
            _, _, context = real(bandit_name, llm_core, task_type)
            return threshold, arm, context
        pm.select_threshold = fixed
        self.outcomes = []
        real_outcome = m.gate_policy.on_write_outcome

        def spy(decision, admitted, max_sim):
            self.outcomes.append(admitted)
            return real_outcome(decision, admitted, max_sim)
        m.gate_policy.on_write_outcome = spy
        return m

    def test_in_band_reject_stays_a_reject(self):
        m = self._linucb()
        self.provider.probe_results = [_probe(0.8)]  # 0.68 <= 0.8 < 0.88
        resp = m.address_request(_add(PROFILE_RUST, "m1"))
        w = self._events(kind="write")[-1]
        self.assertIsNone(resp.memory_id)
        self.assertEqual(w["decision"], "reject")
        self.assertIsNone(w["tier"])
        self.assertTrue(w["shadow_id"])
        self.assertNotIn("m1", self.provider.store)
        self.assertEqual(self.store.list_probation(), [])
        # The bandit saw exactly what it decided: one reject outcome,
        # and nothing recorded as an admit to credit later.
        self.assertEqual(self.outcomes, [False])
        self.assertEqual(m._pending_reward_decisions, {})

    def test_the_same_write_is_probation_under_static(self):
        m = self._manager(tiers=self.BAND)           # static, T=0.7
        self.provider.probe_results = [_probe(0.8)]
        m.address_request(_add(PROFILE_RUST, "m1"))
        self.assertEqual(self._events(kind="write")[-1]["tier"],
                         "probation")

    def test_startup_warning_only_for_linucb_with_a_band(self):
        from aios.memory import manager as manager_mod

        def init(mode, band):
            m = MemoryManager.__new__(MemoryManager)
            m._gate_policy_mode = mode
            m._init_write_tiers({"write_tiers": {"probation_band": band}})
            return m

        with self.assertLogs(manager_mod.logger, "WARNING") as logs:
            init("linucb", 0.2)
        self.assertEqual(len(logs.records), 1)
        self.assertIn("probation_band=0.2 is IGNORED",
                      logs.records[0].getMessage())
        for mode, band in (("linucb", 0.0), ("static", 0.2),
                           ("none", 0.2)):
            with self.assertNoLogs(manager_mod.logger, "WARNING"):
                init(mode, band)

    def test_learner_mode_is_allowed(self):
        from aios.memory.learner.write_tiers import probation_allowed
        cfg = WriteTiersConfig.from_config({"write_tiers": self.BAND})
        self.assertTrue(probation_allowed(cfg, "learner"))
        self.assertTrue(probation_allowed(cfg, "static"))
        self.assertFalse(probation_allowed(cfg, "linucb"))
        self.assertFalse(probation_allowed(cfg, "none"))
        self.assertFalse(probation_allowed(WriteTiersConfig(), "static"))


class ProbationLifecycleTest(_Base):
    TIERS = {"probation_band": 0.2, "probation_max_injections": 3,
             "probation_max_trials": 3}

    def _probation_memory(self, memory_id="m1", trial_id="0"):
        m = self._manager(tiers=self.TIERS)
        self.provider.probe_results = [_probe(0.8, "near1")]
        m.address_request(_add(PROFILE_RUST, memory_id, trial_id=trial_id))
        self.assertEqual(self.store.get_memory_stats(memory_id).tier,
                         "probation")
        return m

    def test_promoted_on_first_used_label(self):
        self._probation_memory()
        self._usage("m1", used=False)
        self.assertEqual(self._events(kind="tier"), [])
        self._usage("m1", used=True, trial_id="2")
        [t] = self._events(kind="tier")
        self.assertEqual(
            (t["memory_id"], t["action"], t["reason"], t["trial_id"]),
            ("m1", "promote", "used", "2"))
        self.assertIsNone(t["shadow_id"])
        self.assertEqual(self.provider.store["m1"]["metadata"]["tier"],
                         "active")
        stat = self.store.get_memory_stats("m1")
        self.assertEqual((stat.tier, stat.injected, stat.used),
                         ("active", 2, 1))
        # An active memory is no longer tracked: more unused injections
        # never expire it.
        for i in range(5):
            self._usage("m1", used=False, trial_id=str(3 + i))
        self.assertEqual(len(self._events(kind="tier")), 1)
        self.assertIn("m1", self.provider.store)

    def test_expires_after_max_injections_without_use(self):
        self._probation_memory()
        self._usage("m1", used=False, trial_id="1")
        self._usage("m1", used=False, trial_id="2")
        self.assertIn("m1", self.provider.store)
        self._usage("m1", used=False, trial_id="3")
        self.assertNotIn("m1", self.provider.store)   # removed from store
        [t] = self._events(kind="tier")
        self.assertEqual((t["memory_id"], t["action"], t["reason"]),
                         ("m1", "expire", "max_injections"))
        row = self.store.get_shadow(t["shadow_id"])    # present in shadow
        self.assertEqual(row.reason, "probation_expired")
        self.assertEqual(row.text, PROFILE_RUST)
        self.assertEqual((row.user_id, row.memory_type, row.trial_id),
                         ("u", "profile", "0"))
        self.assertAlmostEqual(row.max_sim, 0.8)
        self.assertEqual(row.nearest_memory_id, "near1")
        self.assertEqual(self.store.get_memory_stats("m1").tier, "expired")
        self.assertEqual(self.store.list_probation("u"), [])

    def test_expires_after_max_trials_without_being_kept(self):
        self._probation_memory(trial_id="0")
        self._reward("0")                    # the writing trial: not idle
        self.assertEqual(self.store.get_memory_stats("m1").idle_trials, 0)
        self._reward("1")
        self._reward("2")
        self.assertIn("m1", self.provider.store)
        self._reward("3")
        self.assertNotIn("m1", self.provider.store)
        [t] = self._events(kind="tier")
        self.assertEqual((t["action"], t["reason"], t["trial_id"]),
                         ("expire", "max_trials", "3"))
        self.assertEqual(self.store.get_shadow(t["shadow_id"]).reason,
                         "probation_expired")

    def test_candidate_every_trial_but_never_kept_expires(self):
        """The shape of the probation smoke log (static, qwen similarity
        threshold 0.9): the memory is a retrieval CANDIDATE on every
        trial, the similarity gate keeps nothing, nothing is injected.
        Being a candidate must not keep it on probation forever."""
        self._probation_memory(trial_id="0")
        self._reward("0", retrieved=["m1"])  # the writing trial
        self._reward("1", retrieved=["m1"])
        self._reward("2", retrieved=["m1"])
        stat = self.store.get_memory_stats("m1")
        self.assertEqual((stat.idle_trials, stat.retrieved), (2, 2))
        self.assertIn("m1", self.provider.store)
        self._reward("3", retrieved=["m1"])
        self.assertNotIn("m1", self.provider.store)
        [t] = self._events(kind="tier")
        self.assertEqual((t["action"], t["reason"], t["trial_id"]),
                         ("expire", "max_trials", "3"))
        self.assertEqual(self.store.get_shadow(t["shadow_id"]).reason,
                         "probation_expired")

    def test_kept_by_the_similarity_gate_resets_the_idle_count(self):
        self._probation_memory()
        self._reward("1")
        self._reward("2", retrieved=["m1"])
        self.assertEqual(self.store.get_memory_stats("m1").idle_trials, 2)
        self._reward("3", kept=["m1"])
        stat = self.store.get_memory_stats("m1")
        self.assertEqual((stat.idle_trials, stat.retrieved), (0, 2))
        self._reward("4")
        self._reward("5")
        self.assertIn("m1", self.provider.store)
        self.assertEqual(self._events(kind="tier"), [])

    def test_injection_resets_the_idle_count(self):
        self._probation_memory()
        self._reward("1")
        self._reward("2")
        self._reward("3", injected=["m1"])
        self.assertEqual(self.store.get_memory_stats("m1").idle_trials, 0)
        self.assertEqual(self._events(kind="tier"), [])

    def test_another_users_trials_do_not_age_the_memory(self):
        self._probation_memory()
        for t in ("1", "2", "3", "4"):
            self.el.log_reward(run_id="r", trial_id=t, user_id="someone",
                               llm_core="q", reward_value=3.0)
        self.assertEqual(self.store.get_memory_stats("m1").idle_trials, 0)

    def test_failed_delete_leaves_the_memory_on_probation(self):
        self._probation_memory()
        self.provider.delete_user_memory = lambda mid, uid: False
        for t in ("1", "2", "3"):
            self._usage("m1", used=False, trial_id=t)
        self.assertEqual(self._events(kind="tier"), [])
        self.assertEqual(self.store.get_memory_stats("m1").tier, "probation")
        self.assertEqual(self.store.list_shadow(), [])

    def test_expired_memory_is_attributed_to_the_write_gate(self):
        self._probation_memory()
        for t in ("1", "2", "3"):
            self._usage("m1", used=False, trial_id=t)
        [write] = self._events(kind="write")
        [tier] = self._events(kind="tier")
        fact = {"fact_id": "f", "category": "profile_language",
                "text": "x", "value": "Rust"}
        [att] = attribute_misses(
            [], [write, tier], [fact], scorer=lambda a, b: (0.0, 0.0),
            semantic_threshold=0.7, lexical_threshold=0.35)
        self.assertEqual(att.attribution, "write_gate")
        self.assertEqual(att.matched_memory_id,
                         f"shadow:{tier['shadow_id']}")
        # Without the expiry it is still a stored memory.
        [att] = attribute_misses(
            [], [write], [fact], scorer=lambda a, b: (0.0, 0.0),
            semantic_threshold=0.7, lexical_threshold=0.35)
        self.assertEqual(att.attribution, "retrieval_miss")

    def test_fold_counts_probation_promote_and_expire(self):
        self._probation_memory("m1", trial_id="0")
        self.provider.probe_results = [_probe(0.85)]
        self._manager(tiers=self.TIERS, wire=False).address_request(
            _add(PROFILE, "m2", trial_id="0"))
        self._usage("m1", used=True, trial_id="1")
        for t in ("1", "2", "3"):
            self._usage("m2", used=False, trial_id=t)
        rows = fold_run(self._events())
        self.assertEqual(rows["0"]["probation_writes"], 2)
        self.assertEqual((rows["1"]["promoted"], rows["1"]["expired"]),
                         (1, 0))
        self.assertEqual((rows["3"]["promoted"], rows["3"]["expired"]),
                         (0, 1))


# --------------------------------------------------------------------------
def _w(decision, memory_id=None, trial="0", **extra):
    base = {"event": "write", "trial_id": trial, "user_id": "u",
            "decision": decision, "memory_id": memory_id,
            "max_sim": 0.8, "threshold": 0.7, "fact_type": "profile:new",
            "fields_changed": [], "shadow_id": None,
            "tier": "active" if decision == "admit" else None}
    base.update(extra)
    return base


class WriteTiersCheckTest(unittest.TestCase):
    def _check(self, events, expect_shadow=None):
        return check_episodes._check_write_tiers(
            events, "static", expect_shadow)

    def test_good_log_passes(self):
        events = [
            _w("admit", "a"),
            _w("reject", shadow_id="s1"),
            _w("admit", "p1", tier="probation"),
            _w("admit", "p2", tier="probation"),
            _w("admit", "p3", tier="probation"),
            {"event": "tier", "memory_id": "p1", "action": "promote"},
            {"event": "tier", "memory_id": "p2", "action": "expire",
             "shadow_id": "s2"},
        ]
        ok, detail = self._check(events, expect_shadow=True)
        self.assertTrue(ok, detail)
        self.assertIn("promoted 1, expired 1, pending 1", detail)

    def test_pre_subtask_12_log_passes_vacuously(self):
        old = [{"event": "write", "decision": "reject", "max_sim": 0.9}]
        ok, detail = self._check(old)
        self.assertTrue(ok)
        self.assertIn("pre-write-tiers", detail)
        self.assertFalse(self._check(old, expect_shadow=True)[0])

    def test_write_without_fact_type_fails(self):
        ok, detail = self._check([_w("admit", "a"),
                                  _w("admit", "b", fact_type=None)])
        self.assertFalse(ok)
        self.assertIn("fact_type", detail)

    def test_fact_typing_off_for_the_whole_run_is_fine(self):
        ok, _ = self._check([_w("admit", "a", fact_type=None),
                             _w("admit", "b", fact_type=None)])
        self.assertTrue(ok)

    def test_reject_without_shadow_id_fails_when_shadow_is_on(self):
        events = [_w("reject", shadow_id="s1"), _w("reject")]
        self.assertFalse(self._check(events)[0])           # inferred on
        self.assertFalse(self._check([_w("reject")], True)[0])
        self.assertTrue(self._check([_w("reject")])[0])    # shadow off
        self.assertFalse(self._check(
            [_w("reject", shadow_id="s1")], False)[0])

    def test_ungated_reject_needs_no_shadow_id(self):
        # A provider failure under none/native: no probe, no gate reject.
        events = [_w("reject", max_sim=None, threshold=None,
                     fact_type=None), _w("admit", "a")]
        self.assertTrue(self._check(events, expect_shadow=True)[0])

    def test_bad_tier_events_fail(self):
        base = [_w("admit", "p1", tier="probation"), _w("admit", "a")]
        cases = {
            "invalid action": {"memory_id": "p1", "action": "demote"},
            "not admitted as probation": {"memory_id": "a",
                                          "action": "promote"},
            "no shadow_id": {"memory_id": "p1", "action": "expire"},
        }
        for needle, tier in cases.items():
            ok, detail = self._check(base + [dict(tier, event="tier")])
            self.assertFalse(ok, needle)
            self.assertIn(needle, detail)
        twice = base + [
            {"event": "tier", "memory_id": "p1", "action": "promote"},
            {"event": "tier", "memory_id": "p1", "action": "expire",
             "shadow_id": "s"}]
        self.assertIn("two tier events", self._check(twice)[1])

    def test_store_count_may_drop_by_the_number_of_expiries(self):
        def counts(*values):
            return [{"event": "store_count", "user_id": "u",
                     "trial_id": str(i), "stored_count": v}
                    for i, v in enumerate(values)]
        expire = {"event": "tier", "user_id": "u", "action": "expire"}
        check = check_episodes._check_store_count_monotonic
        self.assertFalse(check(counts(3, 2), "static")[0])
        self.assertTrue(check(counts(3, 2) + [expire], "static")[0])
        self.assertFalse(check(counts(3, 1) + [expire], "static")[0])
        self.assertFalse(check(counts(3, 2, 1) + [expire], "static")[0])
        self.assertTrue(check(counts(3, 2, 1) + [expire, expire],
                              "static")[0])
        other = dict(expire, user_id="someone else")
        self.assertFalse(check(counts(3, 2) + [other], "static")[0])

    def test_check_is_registered(self):
        self.assertIn("write_tiers", [name for name, _ in
                                      check_episodes._CHECKS])


if __name__ == "__main__":
    unittest.main(verbosity=2)

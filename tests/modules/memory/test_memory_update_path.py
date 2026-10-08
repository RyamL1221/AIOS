"""The kernel ``update_memory`` path (Subtask 13).

``MemoryManager`` compares an update's content with the stored content:
an unchanged update is a no-op (the provider is not called), a changed
one is applied, and both log a ``write`` event (``decision="noop"`` /
``"update"``) with the fact type against the OLD content.

The last class runs against a REAL local Mem0 + ChromaDB store (needs a
local Ollama serving ``nomic-embed-text``; skipped otherwise).

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_memory_update_path.py
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
for _p in (_ROOT, _HERE):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from cerebrum.memory.apis import MemoryQuery, MemoryResponse  # noqa: E402

from aios.memory.learner.fact_types import same_content  # noqa: E402
from aios.memory.note import MemoryNote  # noqa: E402
from aios.syscall.memory import MemorySyscall  # noqa: E402
from aios.memory.learner import attribution  # noqa: E402
from scripts import check_episodes, fact_type_report  # noqa: E402
from scripts.episodes import fold_run  # noqa: E402
from test_write_tiers import FakeProvider, _Base  # noqa: E402

OLLAMA = "http://localhost:11434"
USER = "u"
PROFILE = ('{"user_name": "Emily Chen", "preferred_tools": ["Git", "Jira"], '
           '"preferred_language": "Python", "response_style": "casual"}')
# Same facts: different key order, list order, case and spacing.
PROFILE_SAME = ('{"preferred_language": " python ", "user_name": '
                '"Emily Chen", "response_style": "Casual", '
                '"preferred_tools": ["Jira", "Git"]}')
PROFILE_RUST = PROFILE.replace("Python", "Rust")


class UpdatingProvider(FakeProvider):
    """``FakeProvider`` plus the two operations the update path uses."""

    def __init__(self):
        super().__init__()
        self.update_calls = []

    def get_user_memory(self, memory_id, user_id):
        row = self.store.get(memory_id)
        if row is None or row["metadata"].get("user_id") != user_id:
            return None
        return {"content": row["content"],
                "metadata": dict(row["metadata"])}

    def update_memory(self, note):
        self.update_calls.append((note.id, note.content))
        row = self.store.get(note.id)
        owner = (note.metadata or {}).get("user_id")
        if row is None or row["metadata"].get("user_id") != owner:
            return MemoryResponse(success=False, error="not found")
        if note.content is not None:
            self.store[note.id]["content"] = note.content
        return MemoryResponse(success=True, memory_id=note.id)


def _update(memory_id, content, user_id=USER, memory_type="profile",
            trial_id="1", with_metadata=True, metadata=None):
    params = {"memory_id": memory_id, "content": content}
    if metadata is not None:
        params["metadata"] = metadata
    elif with_metadata:
        params["metadata"] = {
            "user_id": user_id, "memory_type": memory_type,
            "owner_agent": "profile_agent", "sharing_policy": "shared",
            "trial_id": trial_id, "run_id": "r",
            "llm_core": "qwen2.5:7b"}
    return MemorySyscall("profile_agent", MemoryQuery(
        operation_type="update_memory", params=params))


class SameContentTest(unittest.TestCase):
    def test_json_objects_compare_by_normalized_fields(self):
        self.assertTrue(same_content(PROFILE_SAME, PROFILE))
        self.assertFalse(same_content(PROFILE_RUST, PROFILE))

    def test_text_compares_trimmed(self):
        self.assertTrue(same_content("  hello there\n", "hello there"))
        self.assertFalse(same_content("hello there", "Hello there"))
        self.assertFalse(same_content(PROFILE, "hello"))


class UpdatePathTest(_Base):
    def setUp(self):
        super().setUp()
        self.provider = UpdatingProvider()
        self.provider.store["m1"] = {
            "content": PROFILE,
            "metadata": {"user_id": USER, "memory_type": "profile",
                         "tier": "active"}}
        self.manager = self._manager(mode="none")

    def _writes(self):
        return self._events(kind="write")

    def test_unchanged_update_is_a_noop(self):
        resp = self.manager.address_request(_update("m1", PROFILE_SAME))
        self.assertTrue(resp.success)
        self.assertEqual(resp.memory_id, "m1")
        self.assertEqual(self.provider.update_calls, [])
        self.assertEqual(self.provider.store["m1"]["content"], PROFILE)
        (event,) = self._writes()
        self.assertEqual(event["decision"], "noop")
        self.assertEqual(event["memory_id"], "m1")
        self.assertEqual(event["fact_type"], "profile:unchanged")
        self.assertEqual(event["fields_changed"], [])
        self.assertEqual(event["trial_id"], "1")
        self.assertEqual(event["user_id"], USER)
        self.assertEqual(event["memory_type"], "profile")

    def test_changed_update_is_applied_and_typed_against_old(self):
        resp = self.manager.address_request(_update("m1", PROFILE_RUST))
        self.assertTrue(resp.success)
        self.assertEqual(self.provider.update_calls,
                         [("m1", PROFILE_RUST)])
        (event,) = self._writes()
        self.assertEqual(event["decision"], "update")
        self.assertEqual(event["memory_id"], "m1")
        self.assertEqual(event["fact_type"], "profile:preferred_language")
        self.assertEqual(event["fields_changed"], ["preferred_language"])
        self.assertEqual(event["memory_text"], PROFILE_RUST)
        self.assertEqual(event["nearest_memory_id"], "m1")
        self.assertEqual(event["tier"], "active")
        self.assertIsNone(event["threshold"])
        self.assertIsNone(event["max_sim"])

    def test_updates_are_not_gated(self):
        """A static policy that rejects every add still applies an
        update, and never probes for it."""
        manager = self._manager(mode="static")
        resp = manager.address_request(_update("m1", PROFILE_RUST))
        self.assertTrue(resp.success)
        self.assertEqual(self.provider.probe_calls, 0)
        self.assertEqual(self._writes()[-1]["decision"], "update")

    def test_non_json_text_is_compared_trimmed(self):
        self.provider.store["c1"] = {
            "content": "User: hi\nAssistant: hello",
            "metadata": {"user_id": USER, "memory_type": "conversation"}}
        self.manager.address_request(_update(
            "c1", "User: hi\nAssistant: hello\n",
            memory_type="conversation"))
        self.manager.address_request(_update(
            "c1", "User: hi\nAssistant: goodbye",
            memory_type="conversation"))
        self.assertEqual(
            [e["decision"] for e in self._writes()], ["noop", "update"])
        self.assertEqual(len(self.provider.update_calls), 1)

    def test_failed_update_logs_nothing(self):
        self.provider.store["m1"]["metadata"]["user_id"] = "someone_else"
        resp = self.manager.address_request(_update("m1", PROFILE_RUST))
        self.assertFalse(resp.success)
        self.assertEqual(self._writes(), [])

    def test_metadata_only_update_takes_the_plain_path(self):
        resp = self.manager.address_request(_update(
            "m1", None,
            metadata={"user_id": USER, "sharing_policy": "shared"}))
        self.assertTrue(resp.success)
        self.assertEqual(self.provider.update_calls, [("m1", None)])
        self.assertEqual(self._writes(), [])

    def test_native_mode_writes_an_update_as_a_new_memory(self):
        manager = self._manager(mode="none", native=True)
        resp = manager.address_request(_update("m1", PROFILE_RUST))
        self.assertTrue(resp.success)
        self.assertEqual(self.provider.update_calls, [])
        self.assertEqual(len(self.provider.store), 2)
        self.assertEqual(self._writes()[-1]["decision"], "admit")


def _add(memory_id, content, memory_type="profile", trial_id="0"):
    return MemorySyscall("profile_agent", MemoryQuery(
        operation_type="add_memory",
        params={"content": content, "memory_id": memory_id,
                "metadata": {"user_id": USER, "memory_type": memory_type,
                             "trial_id": trial_id, "run_id": "r",
                             "llm_core": "qwen2.5:7b"}}))


class UpdateEventConsumersTest(_Base):
    """A real admit -> update -> noop event sequence, read by every
    consumer of write events."""

    def setUp(self):
        super().setUp()
        self.provider = UpdatingProvider()

    def _run(self, mode="none"):
        manager = self._manager(mode=mode)
        resp = manager.address_request(_add("ignored", PROFILE))
        self.assertTrue(resp.success)
        (self.memory_id,) = list(self.provider.store)
        manager.address_request(
            _update(self.memory_id, PROFILE_RUST, trial_id="1"))
        manager.address_request(
            _update(self.memory_id, PROFILE_RUST, trial_id="2"))
        events = self._events()
        self.assertEqual(
            [e["decision"] for e in events if e["event"] == "write"],
            ["admit", "update", "noop"])
        return events

    def _assert_checker_accepts(self, mode):
        events = self._run(mode)
        for check in (check_episodes._check_write_gate_signal,
                      check_episodes._check_write_tiers):
            ok, detail = check(events, mode)
            self.assertTrue(ok, detail)

    def test_checker_accepts_update_and_noop_ungated(self):
        self._assert_checker_accepts("none")

    def test_checker_accepts_update_and_noop_gated(self):
        # Gated modes require max_sim / threshold on admits and
        # rejects, but an update has neither.
        self._assert_checker_accepts("static")

    def test_checker_rejects_an_update_of_an_unknown_memory(self):
        events = self._run()
        for e in events:
            if e.get("decision") == "update":
                e["memory_id"] = "never-admitted"
        ok, detail = check_episodes._check_write_tiers(events, "none")
        self.assertFalse(ok)
        self.assertIn("not admitted earlier", detail)

    def test_checker_rejects_an_unknown_decision(self):
        events = self._run()
        events[-1]["decision"] = "upsert"
        ok, detail = check_episodes._check_write_gate_signal(
            events, "none")
        self.assertFalse(ok)
        self.assertIn("unknown write decision", detail)

    def test_attribution_uses_the_latest_text_of_each_memory(self):
        events = self._run()
        stored = attribution._stored_memories(events, [])
        self.assertEqual(stored, [(self.memory_id, PROFILE_RUST)])
        # Before the update, the stored text is the admitted one.
        self.assertEqual(
            attribution._stored_memories(events[:1], []),
            [(self.memory_id, PROFILE)])

    def test_fold_counts_updates_and_noops_per_trial(self):
        rows = fold_run(self._run())
        self.assertEqual(
            [(r["admits"], r["updates"], r["noops"])
             for r in rows.values()],
            [(1, 0, 0), (0, 1, 0), (0, 0, 1)])

    def test_fact_type_report_handles_updates_and_noops(self):
        self._run()
        report = fact_type_report.report_log(
            os.path.join(self.dir, "r.jsonl"))
        self.assertEqual(report["decisions"], {
            "profile:admit": 1, "profile:noop": 1, "profile:update": 1})
        self.assertEqual(report["fact_types"], {
            "profile:new": 1, "profile:preferred_language": 1,
            "profile:unchanged": 1})


def _ollama_has_embedder() -> bool:
    try:
        with urllib.request.urlopen(f"{OLLAMA}/api/tags", timeout=3) as r:
            return b"nomic-embed-text" in r.read()
    except Exception:
        return False


@unittest.skipUnless(
    _ollama_has_embedder(),
    "needs a local Ollama at localhost:11434 serving nomic-embed-text",
)
class RealStoreUpdateTest(unittest.TestCase):
    """``Mem0Provider.update_memory`` on a real Mem0 + Chroma store."""

    OLD = "The user's deployment pipeline runs on Jenkins."
    NEW = "The user keeps bees and harvests honey in late summer."

    def setUp(self):
        from aios.memory.providers.mem0 import Mem0Provider
        self.dir = tempfile.mkdtemp(prefix="update_path_")
        self.provider = Mem0Provider()
        self.provider.initialize({
            "user_id": "default",
            "mode": "kernel",
            "llm": {"provider": "ollama", "config": {
                "model": "qwen2.5:7b", "ollama_base_url": OLLAMA}},
            "embedder": {"provider": "ollama", "config": {
                "model": "nomic-embed-text", "ollama_base_url": OLLAMA}},
            "vector_store": {"provider": "chroma", "config": {
                "collection_name": "update_test", "path": self.dir}},
        })
        self.meta = {"user_id": "real_user", "memory_type": "profile",
                     "owner_agent": "profile_agent",
                     "sharing_policy": "shared", "tier": "probation"}
        resp = self.provider.add_memory(MemoryNote(
            content=self.OLD, metadata=dict(self.meta)))
        self.assertTrue(resp.success, resp.error)
        self.memory_id = resp.memory_id
        other = self.provider.add_memory(MemoryNote(
            content="Tide tables for Cornwall come out in January.",
            metadata={"user_id": "real_user",
                      "memory_type": "conversation"}))
        self.assertTrue(other.success, other.error)

    def tearDown(self):
        try:
            self.provider.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _raw(self):
        client = self.provider._get_client_for_user("real_user")
        got = client.vector_store.collection.get(
            ids=[self.memory_id], include=["metadatas", "embeddings"])
        return dict(got["metadatas"][0]), list(got["embeddings"][0])

    def _top(self, text):
        resp = self.provider.retrieve_memory(MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": text, "k": 1, "user_id": "real_user"}))
        self.assertTrue(resp.success, resp.error)
        return resp.search_results[0]

    def test_update_keeps_metadata_reembeds_and_keeps_the_count(self):
        _, emb_before = self._raw()
        self.assertEqual(self.provider.count_user_memories("real_user"), 2)
        self.assertEqual(
            self.provider.get_user_memory(self.memory_id, "real_user")
            ["content"], self.OLD)

        resp = self.provider.update_memory(MemoryNote(
            content=self.NEW, id=self.memory_id,
            # What the agents send: identity only, no tier.
            metadata={"user_id": "real_user", "memory_type": "profile"}))
        self.assertTrue(resp.success, resp.error)
        self.assertEqual(resp.memory_id, self.memory_id)

        after, emb_after = self._raw()
        self.assertEqual(after["data"], self.NEW)
        for key, value in self.meta.items():
            self.assertEqual(after.get(key), value, key)
        self.assertNotEqual(emb_before, emb_after)
        self.assertEqual(self.provider.count_user_memories("real_user"), 2)

        top = self._top("Does the user keep bees?")
        self.assertEqual(top["memory_id"], self.memory_id)
        self.assertEqual(top["content"], self.NEW)
        self.assertEqual(top["metadata"]["memory_type"], "profile")
        self.assertEqual(top["metadata"]["sharing_policy"], "shared")

    def test_update_without_user_id_does_not_find_the_memory(self):
        """The id lives in the user's own collection; an update that
        does not say whose it is must fail, not report success."""
        resp = self.provider.update_memory(MemoryNote(
            content=self.NEW, id=self.memory_id, metadata={}))
        self.assertFalse(resp.success)
        self.assertEqual(self._raw()[0]["data"], self.OLD)

    def test_get_user_memory_unknown_id(self):
        self.assertIsNone(
            self.provider.get_user_memory("no-such-id", "real_user"))


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Mem0 ``get_all`` default page cap (Subtask 13, Step 0), against a
REAL local Mem0 + ChromaDB store.

Mem0 2.0.0's ``Memory.get_all`` returns at most ``top_k=20`` rows unless
told otherwise. Every kernel-mode read in ``Mem0Provider`` goes through
``get_all``, so a user with more than 20 stored memories silently lost
the 21st+ from retrieval candidates, from the novelty probe, and from
the raw retrieval the agents use for their upsert existence check.

No kernel: a ``Mem0Provider`` on a temporary Chroma directory. Needs a
local Ollama serving ``nomic-embed-text`` (the embedder); skipped when
it is not reachable.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_mem0_get_all_cap.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.memory.apis import MemoryQuery  # noqa: E402

from aios.memory.note import MemoryNote  # noqa: E402

OLLAMA = "http://localhost:11434"
USER = "cap_user"
N = 25  # more than Mem0's default page of 20
TOPICS = [
    "sourdough starter hydration", "tide tables for Cornwall",
    "violin bow rehair cost", "Kubernetes pod eviction",
    "glacier retreat in Patagonia", "tax treatment of bonds",
    "beekeeping in winter", "marathon taper schedule",
    "espresso grind size", "Latin verb conjugations",
    "roof insulation R-values", "chess endgame tablebases",
    "watercolour paper weights", "diesel injector cleaning",
    "tomato blight prevention", "sailing knots for mooring",
    "Icelandic sagas reading list", "transistor biasing",
    "pottery kiln firing curve", "bird migration over Gibraltar",
    "orchestral percussion setup", "saffron harvest season",
    "railway signalling blocks", "kayak roll technique",
    "medieval manuscript pigments",
]
# The LAST memory written: outside Mem0's default first page.
LAST_TEXT = (
    "Standing note 24: the user is researching "
    "medieval manuscript pigments this month."
)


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
class Mem0GetAllCapTest(unittest.TestCase):
    """One user with 25 memories; the 21st+ must stay visible."""

    @classmethod
    def setUpClass(cls):
        from aios.memory.providers.mem0 import Mem0Provider
        cls.dir = tempfile.mkdtemp(prefix="get_all_cap_")
        cls.provider = Mem0Provider()
        cls.provider.initialize({
            "user_id": "default",
            "mode": "kernel",
            # Never called (kernel mode writes with infer=False); set so
            # Mem0 does not default to an OpenAI client.
            "llm": {"provider": "ollama", "config": {
                "model": "qwen2.5:7b", "ollama_base_url": OLLAMA}},
            "embedder": {"provider": "ollama", "config": {
                "model": "nomic-embed-text", "ollama_base_url": OLLAMA}},
            "vector_store": {"provider": "chroma", "config": {
                "collection_name": "cap_test", "path": cls.dir}},
        })
        cls.ids = []
        for i in range(N):
            # The profile is written near the END, like a profile first
            # stored late in a long session.
            mtype = "profile" if i == N - 2 else "conversation"
            resp = cls.provider.add_memory(MemoryNote(
                content=(
                    f"Standing note {i}: the user is researching "
                    f"{TOPICS[i]} this month."
                ),
                metadata={"user_id": USER, "memory_type": mtype,
                          "owner_agent": "ProfileAgent",
                          "sharing_policy": "shared"},
            ))
            assert resp.success, resp.error
            cls.ids.append(resp.memory_id)

    @classmethod
    def tearDownClass(cls):
        try:
            cls.provider.close()
        finally:
            shutil.rmtree(cls.dir, ignore_errors=True)

    def test_store_really_holds_more_than_one_page(self):
        client = self.provider._get_client_for_user(USER)
        self.assertEqual(client.vector_store.collection.count(), N)
        self.assertEqual(len(set(self.ids)), N)

    def test_retrieval_candidates_include_the_21st_plus_memory(self):
        resp = self.provider.retrieve_memory(MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": "What is the user researching?",
                    "k": N + 5, "user_id": USER},
        ))
        self.assertTrue(resp.success, resp.error)
        got = [r.get("memory_id") for r in resp.search_results]
        self.assertEqual(len(got), N)
        self.assertEqual(set(got), set(self.ids))
        for late in self.ids[20:]:
            self.assertIn(late, got)
        # Every candidate carries a real similarity, the late ones too.
        self.assertTrue(all(
            r.get("similarity") is not None
            for r in resp.search_results))

    def test_novelty_probe_sees_a_duplicate_of_a_late_memory(self):
        """The write gate's probe must score the candidate against
        EVERY stored memory: an exact copy of the 25th memory has
        max_sim ~ 1.0, and the late profile counts as a stored type."""
        from aios.memory.manager import MemoryManager
        manager = MemoryManager.__new__(MemoryManager)
        manager.provider = self.provider
        manager._write_tier_tls = threading.local()

        max_sim, has_type = manager._candidate_novelty_probe(
            LAST_TEXT, USER, "profile")
        self.assertGreater(max_sim, 0.99)
        self.assertTrue(has_type)
        self.assertGreater(
            manager._candidate_max_similarity(LAST_TEXT, USER), 0.99)

    def test_raw_retrieval_sees_every_memory(self):
        """``retrieve_memory_raw`` backs the agents' upsert existence
        check ("is there already a profile for this user?")."""
        notes = self.provider.retrieve_memory_raw(MemoryQuery(
            operation_type="retrieve_memory_raw",
            params={"content": "profile", "k": N + 5,
                    "user_id": USER},
        ))
        self.assertEqual({n.id for n in notes}, set(self.ids))
        profiles = [
            n for n in notes
            if (n.metadata or {}).get("memory_type") == "profile"]
        self.assertEqual([n.id for n in profiles], [self.ids[N - 2]])

    def test_await_searchable_finds_a_late_memory(self):
        client = self.provider._get_client_for_user(USER)
        self.assertTrue(self.provider._await_searchable(
            self.ids[-1], USER, max_wait=1.0, interval=0.5,
            client=client))


if __name__ == "__main__":
    unittest.main(verbosity=2)

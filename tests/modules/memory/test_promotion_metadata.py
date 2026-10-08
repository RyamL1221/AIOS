"""Promotion metadata safety (Subtask 12), against a REAL local
Mem0 + ChromaDB store.

Promoting a probation memory sets ``tier="active"`` on the stored
record through ``Mem0Provider.set_user_memory_metadata``. Mem0 keeps the
memory text (``data``), ``user_id``, ``memory_type`` and the sharing
fields in the same Chroma metadata dict, so the update must MERGE the
tier into it — losing any of those keys would make the memory vanish
from ``get_all`` / retrieval or leak past the sharing filter.

No kernel: a ``Mem0Provider`` on a temporary Chroma directory. Needs a
local Ollama serving ``nomic-embed-text`` (the embedder); skipped when
it is not reachable.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_promotion_metadata.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
import urllib.request

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.memory.apis import MemoryQuery  # noqa: E402

from aios.memory.note import MemoryNote  # noqa: E402

OLLAMA = "http://localhost:11434"
USER = "promo_user"
TEXT = "Emily prefers Rust for systems work and reviews in Jira."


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
class PromotionMetadataTest(unittest.TestCase):
    def setUp(self):
        from aios.memory.providers.mem0 import Mem0Provider
        self.dir = tempfile.mkdtemp(prefix="promotion_meta_")
        self.provider = Mem0Provider()
        self.provider.initialize({
            "user_id": "default",
            "mode": "kernel",
            # Never called (kernel mode writes with infer=False); set so
            # Mem0 does not default to an OpenAI client.
            "llm": {"provider": "ollama", "config": {
                "model": "qwen2.5:7b", "ollama_base_url": OLLAMA}},
            "embedder": {"provider": "ollama", "config": {
                "model": "nomic-embed-text", "ollama_base_url": OLLAMA}},
            "vector_store": {"provider": "chroma", "config": {
                "collection_name": "promo_test", "path": self.dir}},
        })

    def tearDown(self):
        try:
            self.provider.close()
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)

    def _raw_metadata(self, memory_id):
        client = self.provider._get_client_for_user(USER)
        got = client.vector_store.collection.get(
            ids=[memory_id], include=["metadatas", "embeddings"])
        self.assertEqual(got["ids"], [memory_id])
        return dict(got["metadatas"][0]), list(got["embeddings"][0])

    def _retrieved_ids(self):
        resp = self.provider.retrieve_memory(MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": "What language does Emily prefer?",
                    "k": 5, "user_id": USER},
        ))
        self.assertTrue(resp.success, resp.error)
        return [r.get("memory_id") for r in resp.search_results]

    def test_promotion_merges_tier_and_keeps_everything_else(self):
        resp = self.provider.add_memory(MemoryNote(
            content=TEXT,
            metadata={"user_id": USER, "memory_type": "profile",
                      "owner_agent": "ProfileAgent",
                      "sharing_policy": "shared", "tier": "probation"},
        ))
        self.assertTrue(resp.success, resp.error)
        memory_id = resp.memory_id

        before, emb_before = self._raw_metadata(memory_id)
        self.assertEqual(before["tier"], "probation")
        self.assertEqual(before["data"], TEXT)
        self.assertEqual(before["user_id"], USER)
        self.assertEqual(before["memory_type"], "profile")
        self.assertIn(memory_id, self._retrieved_ids())
        self.assertEqual(self.provider.count_user_memories(USER), 1)

        self.assertTrue(self.provider.set_user_memory_metadata(
            memory_id, USER, {"tier": "active"}))

        after, emb_after = self._raw_metadata(memory_id)
        self.assertEqual(after["tier"], "active")
        # Every other key Mem0 / the kernel stored is untouched.
        self.assertEqual(
            {k: v for k, v in after.items() if k != "tier"},
            {k: v for k, v in before.items() if k != "tier"},
        )
        for key in ("data", "user_id", "memory_type", "owner_agent",
                    "sharing_policy"):
            self.assertEqual(after.get(key), before[key], key)
        self.assertEqual(emb_after, emb_before)

        # Still stored, still retrievable, with its text intact.
        self.assertEqual(self.provider.count_user_memories(USER), 1)
        self.assertIn(memory_id, self._retrieved_ids())

    def test_unknown_memory_id_is_not_reported_as_promoted(self):
        self.provider.add_memory(MemoryNote(
            content=TEXT, metadata={"user_id": USER,
                                    "memory_type": "profile"}))
        self.assertFalse(self.provider.set_user_memory_metadata(
            "no-such-memory-id", USER, {"tier": "active"}))
        self.assertEqual(self.provider.count_user_memories(USER), 1)


@unittest.skipUnless(
    _ollama_has_embedder(),
    "needs a local Ollama at localhost:11434 serving nomic-embed-text",
)
class StoreCountTest(PromotionMetadataTest):
    """``count_user_memories`` is the episode ``store_count`` metric.
    Mem0 2.0.0's ``get_all`` returns at most ``top_k=20`` rows unless
    told otherwise, so the count must not silently stop at 20."""

    # Only the count test runs here, not the inherited promotion tests.
    test_promotion_merges_tier_and_keeps_everything_else = None
    test_unknown_memory_id_is_not_reported_as_promoted = None

    def test_count_is_not_capped_at_mem0s_default_page(self):
        n = 23
        for i in range(n):
            resp = self.provider.add_memory(MemoryNote(
                content=f"Note {i}: the build number is {1000 + i}.",
                metadata={"user_id": USER, "memory_type": "conversation"},
            ))
            self.assertTrue(resp.success, resp.error)
        client = self.provider._get_client_for_user(USER)
        self.assertEqual(client.vector_store.collection.count(), n)
        self.assertEqual(self.provider.count_user_memories(USER), n)


if __name__ == "__main__":
    unittest.main(verbosity=2)

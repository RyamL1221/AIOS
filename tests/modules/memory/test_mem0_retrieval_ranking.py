"""Kernel-mode retrieval ranks by similarity before truncating to k
(Subtask 13), against a REAL local Mem0 + ChromaDB store.

``Mem0Provider.retrieve_memory`` reads the user's rows with ``get_all``
(storage order) and used to return the first ``k`` of them. Once a user
had more than ``k`` memories, a newer memory could never be a retrieval
candidate, whatever its similarity to the query.

No kernel: a ``Mem0Provider`` on a temporary Chroma directory. Needs a
local Ollama serving ``nomic-embed-text``; skipped when not reachable.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_mem0_retrieval_ranking.py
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
USER = "rank_user"
K = 5
FILLER = [
    "The tide tables for Cornwall are published every January.",
    "A violin bow rehair usually costs about sixty pounds.",
    "Glaciers in Patagonia have retreated for decades.",
    "Winter beekeeping means leaving the hive closed.",
    "An espresso grind should feel like fine sand.",
    "Roof insulation is rated by its R-value.",
    "Watercolour paper is sold by weight in gsm.",
    "Tomato blight spreads in warm wet weather.",
]
TARGET = "The user's deployment pipeline runs on Jenkins with Docker."
QUERY = "Which tool does the user's deployment pipeline run on?"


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
class RetrievalRankingTest(unittest.TestCase):
    """Nine memories, k=5; the most similar one was stored LAST."""

    @classmethod
    def setUpClass(cls):
        from aios.memory.providers.mem0 import Mem0Provider
        cls.dir = tempfile.mkdtemp(prefix="retrieval_rank_")
        cls.provider = Mem0Provider()
        cls.provider.initialize({
            "user_id": "default",
            "mode": "kernel",
            "llm": {"provider": "ollama", "config": {
                "model": "qwen2.5:7b", "ollama_base_url": OLLAMA}},
            "embedder": {"provider": "ollama", "config": {
                "model": "nomic-embed-text", "ollama_base_url": OLLAMA}},
            "vector_store": {"provider": "chroma", "config": {
                "collection_name": "rank_test", "path": cls.dir}},
        })
        cls.ids = []
        # Fillers are the assistant's private conversation memories;
        # the target is another agent's SHARED memory, stored last.
        for text in FILLER:
            cls.ids.append(cls._add(
                text, "conversation", "assistant_agent", "private"))
        cls.target_id = cls._add(
            TARGET, "task_context", "task_agent", "shared")

    @classmethod
    def _add(cls, text, memory_type, owner, policy):
        resp = cls.provider.add_memory(MemoryNote(
            content=text,
            metadata={"user_id": USER, "memory_type": memory_type,
                      "owner_agent": owner, "sharing_policy": policy},
        ))
        assert resp.success, resp.error
        return resp.memory_id

    @classmethod
    def tearDownClass(cls):
        try:
            cls.provider.close()
        finally:
            shutil.rmtree(cls.dir, ignore_errors=True)

    def _retrieve(self, **extra):
        params = {"content": QUERY, "k": K, "user_id": USER}
        params.update(extra)
        resp = self.provider.retrieve_memory(MemoryQuery(
            operation_type="retrieve_memory", params=params))
        self.assertTrue(resp.success, resp.error)
        return resp.search_results

    def test_most_similar_memory_is_returned_though_stored_last(self):
        results = self._retrieve()
        ids = [r["memory_id"] for r in results]
        self.assertEqual(len(ids), K)
        self.assertEqual(ids[0], self.target_id)

    def test_results_are_in_descending_similarity_order(self):
        sims = [r["similarity"] for r in self._retrieve()]
        self.assertTrue(all(s is not None for s in sims))
        self.assertEqual(sims, sorted(sims, reverse=True))

    def test_ranking_applies_after_the_sharing_filter(self):
        """A cross-agent query sees only shared rows of other agents
        plus its own; the shared target must still rank first."""
        results = self._retrieve(
            agent_name="assistant_agent", sharing_policy="shared")
        self.assertTrue(results)
        self.assertEqual(results[0]["memory_id"], self.target_id)
        self.assertLessEqual(len(results), K)

    def test_without_similarities_storage_order_is_kept(self):
        """Ties keep storage order: with the similarity probe returning
        nothing, every row ties and the first k stored come back."""
        from unittest.mock import patch
        with patch.object(self.provider, "_raw_similarity_by_id",
                          return_value={}):
            ids = [r["memory_id"] for r in self._retrieve()]
        self.assertEqual(ids, self.ids[:K])


if __name__ == "__main__":
    unittest.main(verbosity=2)

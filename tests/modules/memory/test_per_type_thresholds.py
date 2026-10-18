"""Per-memory-type static thresholds (Subtask 16, Step 1).

Override entries may name a ``memory_type``. The novelty gate resolves
the write's type; the similarity gate compares each candidate with the
threshold for ITS type; redundancy stays per model. Configs without a
``memory_type`` entry resolve and decide exactly as before.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest

import yaml
from cerebrum.memory.apis import MemoryQuery

from aios.memory.gating import StaticPolicy
from aios.memory.gating.types import (
    GATE_NOVELTY, GATE_REDUNDANCY, GATE_SIMILARITY, GateContext,
)
from aios.memory.static_thresholds import (
    StaticThresholdConfigError, has_memory_type_overrides,
    normalize_gate_config, resolve_threshold,
)
from tests.modules.memory.test_static_threshold_gate import (
    FakeProvider, _make_manager,
)

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                     ".."))
TYPES = ("profile", "task_context", "conversation", "")

BLOCK = {"default": 0.7, "overrides": [
    {"llm_core": "m", "value": 0.5},                                # wildcard
    {"llm_core": "m", "task_type": "profile", "value": 0.4},        # task
    {"llm_core": "m", "memory_type": "conversation", "value": 1.01},
    {"llm_core": "m", "task_type": "profile",
     "memory_type": "conversation", "value": 0.9},                  # both
]}


class ResolutionTest(unittest.TestCase):

    def test_precedence_most_specific_wins(self):
        r = lambda t, mt=None, llm="m": resolve_threshold(BLOCK, llm, t, mt)
        self.assertEqual(r("profile", "conversation"), 0.9)   # both keys
        self.assertEqual(r("", "conversation"), 1.01)         # memory_type
        self.assertEqual(r("task_context", "conversation"), 1.01)
        self.assertEqual(r("profile", "profile"), 0.4)        # task_type
        self.assertEqual(r("profile"), 0.4)
        self.assertEqual(r("", "profile"), 0.5)               # wildcard
        self.assertEqual(r(""), 0.5)
        self.assertEqual(r("", "conversation", llm="other"), 0.7)  # default

    def test_memory_type_entries_kept_apart(self):
        n = normalize_gate_config(BLOCK)
        self.assertEqual(n["overrides"], {("m", None): 0.5,
                                          ("m", "profile"): 0.4})
        self.assertEqual(n["type_overrides"],
                         {("m", None, "conversation"): 1.01,
                          ("m", "profile", "conversation"): 0.9})
        self.assertTrue(has_memory_type_overrides(BLOCK, "m"))
        self.assertFalse(has_memory_type_overrides(BLOCK, "other"))
        with self.assertRaises(StaticThresholdConfigError):
            normalize_gate_config({"default": 0.7, "overrides": [
                {"llm_core": "m", "memory_type": "", "value": 0.1}]})

    def test_shipped_config_resolves_as_before(self):
        # The shipped blocks name no memory_type: passing one changes
        # nothing, for every gate, model and type.
        with open(os.path.join(_ROOT, "aios", "config",
                               "config.yaml.example")) as fh:
            st = yaml.safe_load(fh)["memory"]["static_thresholds"]
        for gate in ("novelty_threshold", "similarity_threshold",
                     "redundancy_threshold"):
            block = st[gate]
            self.assertEqual(normalize_gate_config(block)["type_overrides"],
                             {})
            for llm in ("qwen2.5:7b", "gpt-4o", "llama3.1:8b", "unknown"):
                for t in TYPES:
                    for mt in TYPES:
                        self.assertEqual(
                            resolve_threshold(block, llm, t, mt or None),
                            resolve_threshold(block, llm, t))


PER_TYPE = {
    "enabled": True,
    "novelty_threshold": {"default": 0.7, "overrides": [
        {"llm_core": "qwen2.5:7b", "memory_type": "conversation",
         "value": 0.0}]},
    "similarity_threshold": {"default": 0.0, "overrides": [
        {"llm_core": "qwen2.5:7b", "memory_type": "conversation",
         "value": 1.01}]},
    "redundancy_threshold": {"default": 1.01, "overrides": [
        {"llm_core": "qwen2.5:7b", "memory_type": "conversation",
         "value": 0.0}]},
}


def _cand(mid, mt, sim, content=None):
    return {"memory_id": mid, "content": content or f"text {mid}",
            "similarity": sim, "metadata": {"memory_type": mt}}


CANDS = [_cand("p", "profile", 0.30), _cand("c1", "conversation", 0.95),
         _cand("t", "task_context", 0.20), _cand("c2", "conversation", 0.4),
         _cand("x", "", 0.10)]


def _query(llm="qwen2.5:7b"):
    return MemoryQuery(operation_type="retrieve_memory",
                       params={"content": "q", "k": 5, "llm_core": llm})


class PolicyTest(unittest.TestCase):

    def test_policy_types(self):
        pol = StaticPolicy(PER_TYPE)
        d = pol.decide(GateContext(
            gate=GATE_SIMILARITY, llm_core="qwen2.5:7b",
            candidate_memory_types=["profile", "conversation"]))
        self.assertEqual(d.threshold, 0.0)
        self.assertEqual(d.thresholds_by_type,
                         {"profile": 0.0, "conversation": 1.01})
        # No conversation candidate, other model, or no candidate types:
        # the single threshold path.
        for ctx in (
            GateContext(gate=GATE_SIMILARITY, llm_core="qwen2.5:7b",
                        candidate_memory_types=["profile"]),
            GateContext(gate=GATE_SIMILARITY, llm_core="gpt-4o",
                        candidate_memory_types=["conversation"]),
            GateContext(gate=GATE_SIMILARITY, llm_core="qwen2.5:7b"),
        ):
            self.assertIsNone(pol.decide(ctx).thresholds_by_type)
        # Novelty uses the write's type; redundancy ignores types.
        nov = lambda mt: pol.decide(GateContext(
            gate=GATE_NOVELTY, llm_core="qwen2.5:7b", task_type=mt,
            memory_type=mt, max_sim=0.1)).threshold
        self.assertEqual(nov("conversation"), 0.0)
        self.assertEqual(nov("profile"), 0.7)
        red = pol.decide(GateContext(gate=GATE_REDUNDANCY,
                                     llm_core="qwen2.5:7b",
                                     memory_type="conversation"))
        self.assertEqual(red.threshold, 1.01)
        self.assertIsNone(red.thresholds_by_type)


class GatePathTest(unittest.TestCase):

    def _apply(self, cfg, llm="qwen2.5:7b", detail=None):
        m = _make_manager(FakeProvider(), static_enabled=True,
                          static_cfg=cfg)
        kept = m._apply_retrieval_policy(list(CANDS), _query(llm),
                                         record_decisions=False,
                                         detail_out=detail)
        return [r["memory_id"] for r in kept]

    def test_per_type_config_drops_only_the_targeted_type(self):
        detail = {}
        self.assertEqual(self._apply(PER_TYPE, detail=detail),
                         ["p", "t", "x"])
        self.assertEqual(detail["similarity_threshold"], 0.0)
        self.assertEqual(detail["similarity_thresholds_by_type"],
                         {"profile": 0.0, "conversation": 1.01,
                          "task_context": 0.0, "": 0.0})
        # Another model has no per-type entry: nothing dropped.
        detail = {}
        self.assertEqual(self._apply(PER_TYPE, llm="gpt-4o", detail=detail),
                         [c["memory_id"] for c in CANDS])
        self.assertIsNone(detail["similarity_thresholds_by_type"])

    def test_config_without_types_decides_as_before(self):
        flat = {"enabled": True,
                "novelty_threshold": {"default": 0.7, "overrides": []},
                "similarity_threshold": {"default": 0.35, "overrides": [
                    {"llm_core": "qwen2.5:7b", "value": 0.35}]},
                "redundancy_threshold": {"default": 1.01, "overrides": []}}
        detail = {}
        self.assertEqual(self._apply(flat, detail=detail), ["c1", "c2"])
        self.assertIsNone(detail["similarity_thresholds_by_type"])

    def test_novelty_gate_uses_the_write_type(self):
        from aios.memory.note import MemoryNote
        m = _make_manager(FakeProvider(probe_similarities=[0.2]),
                          static_enabled=True, static_cfg=PER_TYPE)
        for mt, want in (("conversation", False), ("profile", True)):
            note = MemoryNote(content="hello", metadata={"memory_type": mt})
            admit, decision = m._novelty_gate_admits(note, "u", None)
            self.assertEqual(admit, want, mt)
            self.assertEqual(decision.threshold,
                             0.0 if mt == "conversation" else 0.7)


class RetrievalEventTest(unittest.TestCase):

    def test_event_logs_per_type_thresholds_and_candidate_types(self):
        from aios.memory.context_injector import ContextInjector
        from aios.memory.learner.episodes import EpisodeLogger
        d = tempfile.mkdtemp(prefix="per_type_")
        try:
            el = EpisodeLogger(directory=d)
            inj = ContextInjector.__new__(ContextInjector)
            inj._episode_logger = lambda: el
            inj._episode_llm_core = lambda: "qwen2.5:7b"
            by_type = {"profile": 0.0, "conversation": 1.01}
            inj._log_retrieval_episode(
                user_id="u", trial_id="0", run_id="r", query=None,
                user_text="q", candidates=CANDS[:2], kept=CANDS[:1],
                gate_detail={"similarity_threshold": 0.0,
                             "redundancy_threshold": 1.01,
                             "similarity_thresholds_by_type": by_type})
            ev = json.loads(open(os.path.join(d, "r.jsonl")).readline())
            self.assertEqual(ev["thresholds_by_type"], by_type)
            self.assertEqual([c["memory_type"] for c in ev["candidates"]],
                             ["profile", "conversation"])
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()

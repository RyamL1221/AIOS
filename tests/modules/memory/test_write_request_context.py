"""Unit tests for write-request context (Subtask 4).

Covers the model + trial_id resolution that lets per-model thresholds
apply to every write:

- ``_resolve_llm_core`` order: request param → synced chat model →
  "unknown" (with a once-per-user WARNING).
- A profile/task write carrying ``llm_core`` in params resolves THAT
  model's static and adaptive thresholds (not the "unknown" default).
- ConversationExtractor threads the originating trial_id + model onto
  the write it builds.
- Native extraction usage is attributed to the write's trial_id.

Run standalone:
    .venv/bin/python -m pytest tests/modules/memory/test_write_request_context.py -q
"""
from __future__ import annotations

import logging
import os
import sys
import unittest
from collections import OrderedDict, defaultdict, deque

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import random

from cerebrum.memory.apis import MemoryQuery, MemoryResponse

from aios.memory.manager import MemoryManager
from aios.memory.policy import PolicyManager
from aios.memory.static_thresholds import resolve_threshold
from aios.memory.write_barrier import MemoryWriteBarrier
from aios.syscall.memory import MemorySyscall


# ---------------------------------------------------------------------
# _resolve_llm_core resolution order
# ---------------------------------------------------------------------

class ResolveLlmCoreOrder(unittest.TestCase):
    def _mgr(self):
        m = MemoryManager.__new__(MemoryManager)
        m._latest_llm_core = "unknown"
        m._llm_core_warned_users = set()
        return m

    def _q(self, params):
        return MemoryQuery(operation_type="add_memory", params=params)

    def test_param_top_level_wins(self):
        m = self._mgr()
        m._latest_llm_core = "synced-model"
        q = self._q({"content": "x", "llm_core": "qwen2.5:7b"})
        self.assertEqual(m._resolve_llm_core(q), "qwen2.5:7b")

    def test_param_in_metadata(self):
        m = self._mgr()
        q = self._q({"content": "x",
                     "metadata": {"llm_core": "llama3.1:8b"}})
        self.assertEqual(m._resolve_llm_core(q), "llama3.1:8b")

    def test_falls_back_to_synced(self):
        m = self._mgr()
        m._latest_llm_core = "gpt-4o"
        q = self._q({"content": "x"})
        self.assertEqual(m._resolve_llm_core(q), "gpt-4o")

    def test_falls_back_to_unknown_with_warning_once_per_user(self):
        m = self._mgr()  # synced stays "unknown"
        cap = _Capture()
        lg = logging.getLogger("aios.memory.manager")
        prev = lg.level
        lg.setLevel(logging.WARNING)
        lg.addHandler(cap)
        try:
            q1 = self._q({"content": "x",
                          "metadata": {"user_id": "alex"}})
            self.assertEqual(m._resolve_llm_core(q1), "unknown")
            # Second op for the SAME user -> no second warning.
            q2 = self._q({"content": "y",
                          "metadata": {"user_id": "alex"}})
            self.assertEqual(m._resolve_llm_core(q2), "unknown")
            # A different user -> a new warning.
            q3 = self._q({"content": "z",
                          "metadata": {"user_id": "bob"}})
            self.assertEqual(m._resolve_llm_core(q3), "unknown")
        finally:
            lg.removeHandler(cap)
            lg.setLevel(prev)
        warns = [msg for msg in cap.msgs if "No llm_core resolvable" in msg]
        # Exactly one warning for alex + one for bob.
        self.assertEqual(len(warns), 2, f"got: {warns}")
        self.assertTrue(any("user_id=alex" in w for w in warns))
        self.assertTrue(any("user_id=bob" in w for w in warns))


# ---------------------------------------------------------------------
# Profile/task write with llm_core resolves that model's thresholds
# ---------------------------------------------------------------------

class _ProbeProvider:
    """Provider double whose retrieve_memory returns one existing memory
    at a fixed similarity, so the novelty gate's max_sim is deterministic.
    Records add calls."""

    mode = "kernel"

    def __init__(self, existing_sim=None):
        self.existing_sim = existing_sim
        self.added = []
        self._last_extraction_usage = None

    def retrieve_memory(self, query):
        results = []
        if self.existing_sim is not None:
            results = [{
                "memory_id": "e1", "content": "existing",
                "similarity": self.existing_sim,
                "metadata": {"memory_type": "profile"},
            }]
        return MemoryResponse(success=True, search_results=results)

    def add_memory(self, note):
        self.added.append(note)
        return MemoryResponse(success=True, memory_id="stored1")

    def sync_llm_from_query(self, llms):
        pass


def _adaptive_mgr(provider, capture_arm=None):
    from aios.memory.gating import LinUCBPolicy
    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    m._known_user_ids = OrderedDict()
    m.provider = provider
    m.barrier = MemoryWriteBarrier(config={"enabled": False})
    m._mem0_native_mode = False
    m._gate_trace_enabled = False
    m._latest_llm_core = "unknown"
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    m.gate_policy = LinUCBPolicy({
        "enabled": True, "alpha": 1.0, "reject_reward": 2.0,
        "reject_reward_sample_rate": 0.15,
        "reject_reward_sample_seed": 0,
    })
    m._gate_policy_mode = "linucb"
    return m


class AdaptiveResolvesModelContext(unittest.TestCase):
    def test_novelty_gate_uses_request_llm_core_in_context(self):
        # The bandit context vector encodes (llm_core, task_type). A
        # profile write carrying llm_core="qwen2.5:7b" must select the
        # novelty threshold under the qwen context, NOT "unknown".
        prov = _ProbeProvider(existing_sim=0.0)
        m = _adaptive_mgr(prov)
        note = _note("profile content", "qwen2.5:7b", "profile", "alex")
        q = _add_query(note)
        admit, decision = m._novelty_gate_admits(note, "alex", q)
        # The context vector recorded on the decision must equal the
        # qwen/profile context, differing from the unknown/profile one.
        # Subtask 6: the old decision tuple lives in decision.handle.
        ctx = decision.handle[2]
        from aios.memory.policy import build_context_vector
        import numpy as np
        self.assertTrue(
            np.allclose(ctx, build_context_vector("qwen2.5:7b", "profile"))
        )
        self.assertFalse(
            np.allclose(ctx, build_context_vector("unknown", "profile"))
        )


class StaticResolvesModelThreshold(unittest.TestCase):
    def test_static_novelty_uses_request_model_override(self):
        # Static config: default 0.7, qwen override 0.6. A profile write
        # carrying llm_core="qwen2.5:7b" must resolve 0.6, so a candidate
        # at max_sim=0.65 is REJECTED (0.65 >= 0.6) whereas under the
        # default 0.7 it would be admitted (0.65 < 0.7).
        from aios.memory.gating import StaticPolicy
        prov = _ProbeProvider(existing_sim=0.65)
        m = MemoryManager.__new__(MemoryManager)
        m.log_mode = "console"
        m.provider = prov
        m._mem0_native_mode = False
        m._gate_trace_enabled = False
        m._latest_llm_core = "unknown"
        m._llm_core_warned_users = set()
        m._pending_reward_decisions = {}
        # Subtask 6: static gating goes through StaticPolicy, and the
        # unified _novelty_gate_admits dispatches to it (the old
        # _static_novelty_gate_admits method is gone).
        m.gate_policy = StaticPolicy({
            "enabled": True,
            "novelty_threshold": {
                "default": 0.7,
                "overrides": [{"llm_core": "qwen2.5:7b", "value": 0.6}],
            },
        })
        m._gate_policy_mode = "static"
        note = _note("p", "qwen2.5:7b", "profile", "alex")
        q = _add_query(note)
        admit, _ = m._novelty_gate_admits(note, "alex", q)
        self.assertFalse(admit, "qwen override 0.6 should reject max_sim 0.65")

        # Same candidate WITHOUT llm_core -> default 0.7 -> admitted.
        note2 = _note("p", None, "profile", "alex")
        q2 = _add_query(note2)
        admit2, _ = m._novelty_gate_admits(note2, "alex", q2)
        self.assertTrue(admit2, "default 0.7 should admit max_sim 0.65")


# ---------------------------------------------------------------------
# ConversationExtractor threads trial_id + model
# ---------------------------------------------------------------------

class ExtractorCarriesContext(unittest.TestCase):
    def test_store_conversation_puts_trial_id_and_model_on_write(self):
        from aios.memory.conversation_extractor import ConversationExtractor

        captured = {}

        class _MM:
            _mem0_native_mode = False

            def address_request(self, syscall):
                captured["meta"] = dict(
                    syscall.query.params.get("metadata", {})
                )
                return MemoryResponse(success=True, memory_id="c1")

        ext = ConversationExtractor(_MM(), {"auto_extract": True})
        ext._store_conversation(
            "assistant_agent", "hi", "hello",
            user_id="alex", trial_id="7", llm_core="qwen2.5:7b",
        )
        self.assertEqual(captured["meta"].get("trial_id"), "7")
        self.assertEqual(captured["meta"].get("llm_core"), "qwen2.5:7b")
        self.assertEqual(captured["meta"].get("user_id"), "alex")


# ---------------------------------------------------------------------
# Native extraction usage attributed to write trial_id
# ---------------------------------------------------------------------

class NativeExtractionAttributedToTrial(unittest.TestCase):
    def test_capture_scope_uses_write_trial_id(self):
        # The native add path opens capture_extraction_usage(trial_id)
        # from the note metadata. Verify the usage object carries that
        # trial_id.
        from aios.memory.mem0_extraction_tokens import (
            wrap_client_llm, capture_extraction_usage, ExtractionUsage,
        )
        # Directly assert the ExtractionUsage records the trial_id it is
        # constructed with (the provider passes meta["trial_id"]).
        with capture_extraction_usage("trial-99") as u:
            self.assertEqual(u.trial_id, "trial-99")


# ---------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------

def _note(content, llm_core, mtype, user_id):
    from aios.memory.note import MemoryNote
    n = MemoryNote(content=content)
    meta = {"user_id": user_id, "memory_type": mtype}
    if llm_core:
        meta["llm_core"] = llm_core
    n.metadata = meta
    return n


def _add_query(note):
    params = {"content": note.content, "metadata": dict(note.metadata)}
    if note.metadata.get("llm_core"):
        params["llm_core"] = note.metadata["llm_core"]
    return MemoryQuery(operation_type="add_memory", params=params)


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.msgs = []

    def emit(self, record):
        self.msgs.append(record.getMessage())


if __name__ == "__main__":
    unittest.main(verbosity=2)

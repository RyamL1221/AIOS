"""Test the Option-D injection-diagnostics envelope merge (Subtask 22).

The kernel's ContextInjector produces an internal diagnostics dict whose
per-entry fields are source_agent / similarity / own_or_shared, and only
populates the ``injected_memories`` list when gate_trace is enabled. The
SyscallExecutor.execute_request path (Subtask 22) merges that data onto
the response envelope as a top-level ``injection_diagnostics`` sibling —
translated to the Cerebrum harness's InjectedMemoryEntry field names
(owner_agent / match_score / memory_id) — mirroring the token_usage
sibling pattern, and ONLY when a real per-entry list exists (to avoid a
zero-entry regression below the audit fallback).

This test exercises execute_request with stubbed collaborators (no
kernel, no network) and asserts:

1. When injection_diag carries a non-empty injected_memories list, the
   returned dict has a top-level ``injection_diagnostics`` with the
   harness field names and the kernel injected_count.
2. When injection_diag has injected_count>0 but NO injected_memories
   list (gate_trace off), the sibling is NOT attached (regression guard).
3. When injection_diag has an empty injected_memories list, the sibling
   is NOT attached.

Run standalone:

    python tests/modules/syscall/test_injection_diagnostics_envelope.py
"""
from __future__ import annotations

import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.llm.apis import LLMQuery
from aios.syscall.syscall import SyscallExecutor


class _StubInjector:
    """Stands in for ContextInjector: returns (query, diagnostics)."""

    def __init__(self, diagnostics):
        self._diag = diagnostics

        class _MM:
            def sync_llm_from_query(self, llms):
                pass

        self.memory_manager = _MM()

    def inject(self, agent_name, query, user_id=None, trial_id=None,
               run_id=None):
        return query, self._diag


def _make_executor(diagnostics, llm_response):
    ex = SyscallExecutor()
    ex.context_injector = _StubInjector(diagnostics)
    ex.conversation_extractor = None  # skip extraction branch
    # Stub the LLM syscall so no kernel/network is touched.
    ex.execute_llm_syscall = lambda agent_name, query: dict(llm_response)
    return ex


def _chat_query():
    return LLMQuery(
        messages=[{"role": "user", "content": "hi"}],
        action_type="chat",
    )


# A kernel-native diagnostics dict with a populated per-entry list
# (gate_trace ON): source_agent / similarity / own_or_shared / memory_id
# / memory_type — exactly what ContextInjector._trace_injector emits.
_DIAG_WITH_ENTRIES = {
    "injected_count": 2,
    "resolved_user_id": "alice",
    "injected_memories": [
        {
            "memory_id": "id-1",
            "own_or_shared": "shared",
            "memory_type": "profile",
            "source_agent": "profile_agent",
            "similarity": 0.61,
        },
        {
            "memory_id": "id-2",
            "own_or_shared": "own",
            "memory_type": "conversation",
            "source_agent": "assistant_agent",
            "similarity": None,
        },
    ],
}

# gate_trace OFF: injected_count set, but NO injected_memories key.
_DIAG_NO_LIST = {"injected_count": 3, "resolved_user_id": "bob"}

# empty per-entry list.
_DIAG_EMPTY_LIST = {
    "injected_count": 0,
    "resolved_user_id": "carol",
    "injected_memories": [],
}


class InjectionDiagnosticsEnvelopeTest(unittest.TestCase):

    def test_sibling_attached_and_translated(self):
        """(1) Non-empty list -> sibling with harness field names."""
        ex = _make_executor(_DIAG_WITH_ENTRIES, {"response": "ok"})
        out = ex.execute_request("assistant_agent", _chat_query())
        self.assertIn("injection_diagnostics", out)
        diag = out["injection_diagnostics"]
        self.assertEqual(diag["injected_count"], 2)
        self.assertEqual(len(diag["injected_memories"]), 2)
        e0 = diag["injected_memories"][0]
        # Translated field names (harness InjectedMemoryEntry shape):
        self.assertEqual(e0["owner_agent"], "profile_agent")
        self.assertEqual(e0["match_score"], 0.61)
        self.assertEqual(e0["memory_id"], "id-1")
        self.assertEqual(e0["memory_type"], "profile")
        # No leftover kernel-native keys:
        self.assertNotIn("source_agent", e0)
        self.assertNotIn("similarity", e0)
        self.assertNotIn("own_or_shared", e0)
        # The second (own-conversation) entry is present and preserved:
        e1 = diag["injected_memories"][1]
        self.assertEqual(e1["owner_agent"], "assistant_agent")
        self.assertIsNone(e1["match_score"])

    def test_no_list_means_no_sibling(self):
        """(2) gate_trace off (count>0, no list) -> sibling NOT attached
        (regression guard: an empty diagnostics branch would zero the
        harness count below the audit fallback)."""
        ex = _make_executor(_DIAG_NO_LIST, {"response": "ok"})
        out = ex.execute_request("assistant_agent", _chat_query())
        self.assertNotIn("injection_diagnostics", out)

    def test_empty_list_means_no_sibling(self):
        """(3) Empty injected_memories -> sibling NOT attached."""
        ex = _make_executor(_DIAG_EMPTY_LIST, {"response": "ok"})
        out = ex.execute_request("assistant_agent", _chat_query())
        self.assertNotIn("injection_diagnostics", out)


if __name__ == "__main__":
    unittest.main(verbosity=2)

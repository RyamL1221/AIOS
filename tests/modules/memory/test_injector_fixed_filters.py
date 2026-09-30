"""Lock-down tests for the ContextInjector fixed filters (Subtask 2).

These assert the invariants that keep the three fixed injector filters
(``relevance_threshold``, ``max_injected_memories``, ``max_memory_tokens``)
from silently overriding a retrieve-gate decision, and that a WARNING
tripwire fires if one ever does. Behavior is NOT changed by Subtask 2 —
these tests pin the current behavior so a future provider change (e.g.
one that populates ``score``, making the relevance filter active) is
caught immediately.

Covered:
- The relevance filter keeps results whose ``score`` is ``None``
  (the current Mem0 get_all path always yields ``score=None``).
- ``max_injected_memories`` is passed to the provider as the retrieval
  ``k`` (it is NOT a separate late slice).
- ``_truncate_by_token_budget`` drops lowest-ranked memories first and
  runs after the gate/filters (it operates on the already-ranked list).
- The WARNING tripwire fires when a fixed filter (relevance or token
  budget) drops a memory that passed the gate, naming the id + stage.

Run standalone:
    .venv/bin/python -m pytest tests/modules/memory/test_injector_fixed_filters.py -q
"""
from __future__ import annotations

import logging
import os
import sys
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.llm.apis import LLMQuery
from cerebrum.memory.apis import MemoryResponse

from aios.memory.context_injector import ContextInjector


class _Capture(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def messages(self):
        return [r.getMessage() for r in self.records]

    def warnings(self):
        return [
            r.getMessage() for r in self.records
            if r.levelno >= logging.WARNING
        ]


class _RecordingProvider:
    """Provider double that records the retrieval ``k`` and returns a
    fixed result set."""

    def __init__(self, results):
        self._results = results
        self.retrieve_ks = []

    def retrieve_memory(self, query):
        self.retrieve_ks.append(query.params.get("k"))
        return MemoryResponse(
            success=True, search_results=list(self._results)
        )

    def retrieve_memory_raw(self, query):
        return MemoryResponse(success=True, search_results=[])


class _MMDouble:
    """Minimal MemoryManager double: gates OFF, no barrier, no gate
    trace. Subtask 6: the injector consults ``_gates_active()`` +
    ``gate_policy``; a NonePolicy double reports gates inactive so the
    retrieve gate is skipped and only the fixed filters run (which is
    exactly what these tests exercise)."""

    def __init__(self, provider, gate_trace=False):
        from aios.memory.gating import NonePolicy
        self.provider = provider
        self._gate_trace_enabled = gate_trace
        self.gate_policy = NonePolicy()
        self._gate_policy_mode = "none"

    def _gates_active(self):
        return False


def _mem(mid, score=None, content="c", user_id="alex",
         owner="assistant_agent", mtype="profile",
         sharing="shared"):
    return {
        "memory_id": mid,
        "content": content,
        "score": score,
        "timestamp": "t",
        "metadata": {
            "user_id": user_id,
            "owner_agent": owner,
            "memory_type": mtype,
            "sharing_policy": sharing,
        },
    }


def _make_injector(results, cfg_over=None, gate_trace=False):
    prov = _RecordingProvider(results)
    mm = _MMDouble(prov, gate_trace=gate_trace)
    cfg = {
        "auto_inject": True,
        "max_injected_memories": 10,
        "relevance_threshold": 0.5,
        "max_memory_tokens": 2000,
    }
    if cfg_over:
        cfg.update(cfg_over)
    return ContextInjector(mm, cfg), prov, mm


def _run_inject(ci, agent="assistant_agent", user_id="alex"):
    cap = _Capture()
    lg = logging.getLogger("aios.memory.context_injector")
    prev = lg.level
    lg.setLevel(logging.DEBUG)
    lg.addHandler(cap)
    try:
        lq = LLMQuery(
            llms=[{"name": "gpt-4o", "backend": "openai"}],
            messages=[{"role": "user", "content": "the query"}],
            action_type="chat",
        )
        q2, diag = ci.inject(agent, lq, user_id=user_id, trial_id="t1")
        return q2, diag, cap
    finally:
        lg.removeHandler(cap)
        lg.setLevel(prev)


class RelevanceFilterKeepsNoneScore(unittest.TestCase):
    def test_none_score_memories_are_kept(self):
        # Two memories with score=None (the Mem0 get_all reality) must
        # survive the relevance filter and be injected.
        res = [_mem("a", score=None), _mem("b", score=None)]
        ci, _prov, _mm = _make_injector(res)
        _q, diag, cap = _run_inject(ci)
        self.assertEqual(diag["injected_count"], 2,
                         "None-score memories must not be relevance-dropped")
        # And no tripwire warning fired (nothing was dropped).
        self.assertFalse(
            any("FIXED FILTER OVERRODE GATE" in m for m in cap.warnings()),
            "no tripwire should fire when nothing is dropped",
        )


class MaxInjectedMemoriesIsRetrievalK(unittest.TestCase):
    def test_max_memories_passed_as_k(self):
        res = [_mem(str(i), score=None) for i in range(3)]
        ci, prov, _mm = _make_injector(
            res, cfg_over={"max_injected_memories": 7}
        )
        _run_inject(ci)
        # The own-memory retrieval must request k == max_injected_memories.
        self.assertIn(7, prov.retrieve_ks,
                      "max_injected_memories must be the retrieval k")


class TokenBudgetDropsLowestRankedFirst(unittest.TestCase):
    def test_lowest_ranked_dropped_first(self):
        # Three memories, distinct scores; a token budget sized to fit
        # roughly two memories forces dropping from the tail (lowest
        # score) first. Scores are the ranking key (sorted desc), so the
        # LOW-score memory must be the one dropped, HIGH retained.
        res = [
            _mem("high", score=0.9, content="high " * 8),
            _mem("mid", score=0.6, content="mid " * 8),
            _mem("low", score=0.5, content="low " * 8),
        ]
        # Estimate the budget: the block is header (~a few tokens) plus
        # per-memory lines (~8 words * 1.3 each). Pick a budget that fits
        # 2 memories but not all 3, so exactly the lowest-ranked is cut.
        # Compute empirically from the injector's own estimator so this
        # is robust to the exact header size.
        from aios.memory.context_injector import ContextInjector as _CI
        block2 = _CI._format_memory_block([res[0], res[1]])
        block3 = _CI._format_memory_block(res)
        budget = (
            _CI._estimate_tokens(block2)
            + _CI._estimate_tokens(block3)
        ) // 2  # between the 2-mem and 3-mem block sizes
        ci, _prov, _mm = _make_injector(
            res, cfg_over={"max_memory_tokens": budget}
        )
        _q, diag, _cap = _run_inject(ci)
        sys_msg = (
            _q.messages[0]["content"]
            if _q.messages and _q.messages[0].get("role") == "system"
            else ""
        )
        # Drop-lowest-first: 'high' retained, 'low' dropped.
        self.assertIn("high ", sys_msg,
                      "highest-ranked memory must be retained")
        self.assertNotIn("low ", sys_msg,
                         "lowest-ranked memory must be dropped first")

    def test_token_trim_runs_on_ranked_list_after_filters(self):
        # Sanity: with a generous budget nothing is trimmed and all three
        # (score=None, so relevance keeps them) are injected in
        # score-desc order semantics (all None => stable order kept).
        res = [_mem("a", score=None), _mem("b", score=None),
               _mem("c", score=None)]
        ci, _prov, _mm = _make_injector(
            res, cfg_over={"max_memory_tokens": 100000}
        )
        _q, diag, _cap = _run_inject(ci)
        self.assertEqual(diag["injected_count"], 3)


class TripwireWarnsWhenFilterOverridesGate(unittest.TestCase):
    """The tripwire fires when a fixed filter drops a memory that the
    gate kept. We force each filter to be active."""

    def test_relevance_filter_tripwire(self):
        # Force the relevance filter active by giving a memory a real
        # score BELOW the threshold. Since the (no-op) gate "keeps" it,
        # the relevance drop is a fixed-filter-over-gate event -> WARNING.
        res = [
            _mem("kept", score=0.9),      # passes relevance
            _mem("dropped", score=0.1),   # below relevance_threshold=0.5
        ]
        ci, _prov, _mm = _make_injector(
            res, cfg_over={"relevance_threshold": 0.5}
        )
        _q, diag, cap = _run_inject(ci)
        warns = cap.warnings()
        self.assertTrue(
            any("FIXED FILTER OVERRODE GATE" in m
                and "relevance" in m and "id=dropped" in m
                and "after_relevance" in m
                for m in warns),
            f"expected relevance tripwire naming id=dropped; got {warns}",
        )
        self.assertEqual(diag["injected_count"], 1)

    def test_token_budget_tripwire(self):
        # Force the token budget to drop a gate-passed memory. score=None
        # so relevance keeps both; a tiny budget trims the lowest-ranked.
        res = [
            _mem("keep", score=None, content="keep " * 20),
            _mem("trim", score=None, content="trim " * 20),
        ]
        ci, _prov, _mm = _make_injector(
            res, cfg_over={"max_memory_tokens": 30}
        )
        _q, diag, cap = _run_inject(ci)
        warns = cap.warnings()
        self.assertTrue(
            any("FIXED FILTER OVERRODE GATE" in m
                and "token budget" in m
                and "after_token_budget" in m
                for m in warns),
            f"expected token-budget tripwire; got {warns}",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

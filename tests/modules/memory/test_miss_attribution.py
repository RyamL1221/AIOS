"""Tests for miss attribution + the online subscriber (Subtask 11).

Covers: a planted case for every attribution category; the first-match
ordering when a fact matches several places; the no-match (never_written)
case; and the subscriber buffering + emitting correctly under concurrent
trials. A deterministic exact-match scorer is injected so the tests do
not depend on the MiniLM model.

Every assertion here exercises code added in Subtask 11 (the attribution
module + the miss subscriber + the log_miss event), so the whole file
fails on the pre-change tree (the modules don't exist).

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_miss_attribution.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from aios.memory.learner.attribution import (  # noqa: E402
    attribute_misses,
    ATTRIBUTION_CATEGORIES,
)


def _exact_scorer(fact_text, cand_text):
    """semantic=1.0 iff texts are equal (stripped), else 0; lexical=0."""
    return (1.0, 0.0) if (fact_text or "").strip() == (cand_text or "").strip() \
        else (0.0, 0.0)


def _fact(fid, text, category="profile_name"):
    return {"fact_id": fid, "text": text, "category": category}


class AttributionCategoryTest(unittest.TestCase):
    """One planted fact per category, matched to exactly that category."""

    def _attr_one(self, trial_events, prior_writes, fact):
        res = attribute_misses(
            trial_events, prior_writes, [fact],
            scorer=_exact_scorer,
            semantic_threshold=0.7, lexical_threshold=0.35,
        )
        self.assertEqual(len(res), 1)
        return res[0]

    def test_injected_unused(self):
        trial = [{"event": "injection",
                  "injected": [{"id": "m_inj", "text": "T_INJ"}]}]
        a = self._attr_one(trial, [], _fact("1", "T_INJ"))
        self.assertEqual(a.attribution, "injected_unused")
        self.assertEqual(a.matched_memory_id, "m_inj")
        self.assertEqual(a.match_score, 1.0)

    def test_injection_gate(self):
        # Candidate SURVIVED similarity (in kept_ids) but not injected.
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval",
             "candidates": [{"id": "m_lim", "text": "T_LIM"}],
             "kept_ids": ["m_lim"]},
        ]
        a = self._attr_one(trial, [], _fact("1", "T_LIM"))
        self.assertEqual(a.attribution, "injection_gate")
        self.assertEqual(a.matched_memory_id, "m_lim")

    def test_retrieval_gate(self):
        # Candidate NOT in kept_ids (similarity gate dropped it).
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval",
             "candidates": [{"id": "m_sim", "text": "T_SIM"}],
             "kept_ids": []},
        ]
        a = self._attr_one(trial, [], _fact("1", "T_SIM"))
        self.assertEqual(a.attribution, "retrieval_gate")

    def test_retrieval_miss(self):
        # A STORED (admitted) memory that was not among the candidates.
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval", "candidates": [], "kept_ids": []},
        ]
        prior = [{"event": "write", "decision": "admit",
                  "memory_id": "m_store", "memory_text": "T_STORE"}]
        a = self._attr_one(trial, prior, _fact("1", "T_STORE"))
        self.assertEqual(a.attribution, "retrieval_miss")
        self.assertEqual(a.matched_memory_id, "m_store")

    def test_write_gate(self):
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval", "candidates": [], "kept_ids": []},
            {"event": "write", "decision": "reject",
             "memory_id": "m_rej", "memory_text": "T_REJ"},
        ]
        a = self._attr_one(trial, [], _fact("1", "T_REJ"))
        self.assertEqual(a.attribution, "write_gate")

    def test_never_written(self):
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval", "candidates": [], "kept_ids": []},
        ]
        a = self._attr_one(trial, [], _fact("1", "T_NOWHERE"))
        self.assertEqual(a.attribution, "never_written")
        self.assertIsNone(a.matched_memory_id)


class AttributionOrderingTest(unittest.TestCase):
    """When a fact matches in several places, the FIRST category in the
    priority order wins."""

    def _attr(self, trial, prior, fact):
        return attribute_misses(
            trial, prior, [fact], scorer=_exact_scorer,
            semantic_threshold=0.7, lexical_threshold=0.35,
        )[0]

    def test_injected_beats_everything(self):
        # Same text appears injected, as a kept-but-not-injected
        # candidate, as a dropped candidate, as a stored memory, and as a
        # reject. injected_unused must win.
        text = "T_SHARED"
        trial = [
            {"event": "injection",
             "injected": [{"id": "m_inj", "text": text}]},
            {"event": "retrieval",
             "candidates": [
                 {"id": "m_inj", "text": text},
                 {"id": "m_lim", "text": text},
                 {"id": "m_sim", "text": text},
             ],
             "kept_ids": ["m_inj", "m_lim"]},
            {"event": "write", "decision": "reject",
             "memory_id": "m_rej", "memory_text": text},
        ]
        prior = [{"event": "write", "decision": "admit",
                  "memory_id": "m_store", "memory_text": text}]
        a = self._attr(trial, prior, _fact("1", text))
        self.assertEqual(a.attribution, "injected_unused")

    def test_injection_gate_beats_retrieval_and_below(self):
        # Not injected; appears as kept-not-injected (injection_gate),
        # dropped (retrieval_gate), and reject (write_gate). injection_gate wins.
        text = "T_SHARED2"
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval",
             "candidates": [
                 {"id": "m_lim", "text": text},
                 {"id": "m_sim", "text": text},
             ],
             "kept_ids": ["m_lim"]},
            {"event": "write", "decision": "reject",
             "memory_id": "m_rej", "memory_text": text},
        ]
        a = self._attr(trial, [], _fact("1", text))
        self.assertEqual(a.attribution, "injection_gate")

    def test_retrieval_miss_beats_write_gate(self):
        # Stored (not a candidate) AND rejected → retrieval_miss wins.
        text = "T_SHARED3"
        trial = [
            {"event": "injection", "injected": []},
            {"event": "retrieval", "candidates": [], "kept_ids": []},
            {"event": "write", "decision": "reject",
             "memory_id": "m_rej", "memory_text": text},
        ]
        prior = [{"event": "write", "decision": "admit",
                  "memory_id": "m_store", "memory_text": text}]
        a = self._attr(trial, prior, _fact("1", text))
        self.assertEqual(a.attribution, "retrieval_miss")


class SubscriberTest(unittest.TestCase):
    """The miss subscriber buffers trial events and emits one miss event
    per missing fact when the reward arrives — correctly under concurrent
    trials."""

    def _mk_logger(self):
        from aios.memory.learner.episodes import EpisodeLogger
        d = tempfile.mkdtemp(prefix="miss_sub_")
        return EpisodeLogger(directory=d, enabled=True), d

    def _read(self, d, run_id):
        path = os.path.join(d, f"{run_id}.jsonl")
        return [json.loads(x) for x in open(path) if x.strip()]

    def test_emits_one_miss_per_fact(self):
        from aios.memory.learner.miss_subscriber import (
            register_miss_subscriber,
        )
        el, d = self._mk_logger()
        register_miss_subscriber(el, scorer=_exact_scorer)
        el.log_write(run_id="r", trial_id="0", user_id="u", llm_core="q",
                     memory_type="profile", gate="novelty", threshold=0.9,
                     max_sim=0.95, decision="reject", memory_id="mrej",
                     content_tokens=3, memory_text="T_REJ")
        el.log_reward(run_id="r", trial_id="0", user_id="u", llm_core="q",
                      reward_value=3.0, judge_scores={},
                      missing_facts=[_fact("1", "T_REJ"),
                                     _fact("2", "T_NOWHERE")])
        rows = self._read(d, "r")
        misses = [x for x in rows if x["event"] == "miss"]
        self.assertEqual(len(misses), 2)
        by_fact = {m["fact_id"]: m["attribution"] for m in misses}
        self.assertEqual(by_fact["1"], "write_gate")
        self.assertEqual(by_fact["2"], "never_written")
        el.close()

    def test_reward_without_missing_facts_emits_nothing(self):
        from aios.memory.learner.miss_subscriber import (
            register_miss_subscriber,
        )
        el, d = self._mk_logger()
        register_miss_subscriber(el, scorer=_exact_scorer)
        el.log_reward(run_id="r", trial_id="0", user_id="u", llm_core="q",
                      reward_value=4.0, judge_scores={}, missing_facts=[])
        rows = self._read(d, "r")
        self.assertEqual([x for x in rows if x["event"] == "miss"], [])
        el.close()

    def test_concurrent_trials(self):
        """Interleave events for many trials from many threads; each
        trial's reward must still produce exactly its own facts' misses,
        attributed against its OWN buffered events."""
        from aios.memory.learner.miss_subscriber import (
            register_miss_subscriber,
        )
        el, d = self._mk_logger()
        register_miss_subscriber(el, scorer=_exact_scorer)
        n = 12

        def run_trial(t):
            tid = str(t)
            # Each trial rejects a unique text; the reward's missing fact
            # matches that text → write_gate for that trial only.
            el.log_write(run_id="r", trial_id=tid, user_id="u", llm_core="q",
                         memory_type="profile", gate="novelty", threshold=0.9,
                         max_sim=0.95, decision="reject",
                         memory_id=f"m{t}", content_tokens=3,
                         memory_text=f"TXT_{t}")
            el.log_reward(run_id="r", trial_id=tid, user_id="u", llm_core="q",
                          reward_value=3.0, judge_scores={},
                          missing_facts=[_fact("1", f"TXT_{t}")])

        threads = [threading.Thread(target=run_trial, args=(t,))
                   for t in range(n)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()

        rows = self._read(d, "r")
        misses = [x for x in rows if x["event"] == "miss"]
        # Exactly one miss per trial, each attributed to its own reject.
        self.assertEqual(len(misses), n)
        for m in misses:
            self.assertEqual(m["attribution"], "write_gate")
            t = m["trial_id"]
            self.assertEqual(m["matched_memory_id"], f"m{t}")
        el.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)

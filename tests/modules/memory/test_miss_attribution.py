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

    def test_redundancy_drop_is_injection_gate(self):
        # The retrieval event's kept_ids are taken after BOTH retrieve
        # gates, so a redundancy drop is missing from them; the injection
        # event's redundancy_drops says it passed the similarity gate.
        trial = [
            {"event": "retrieval",
             "candidates": [{"id": "m_keep", "text": "T_KEEP"},
                            {"id": "m_dup", "text": "T_DUP"}],
             "kept_ids": ["m_keep"]},
            {"event": "injection",
             "injected": [{"id": "m_keep", "text": "T_KEEP"}],
             "redundancy_drops": [{"dropped_id": "m_dup",
                                   "kept_id": "m_keep",
                                   "similarity": 0.91}]},
        ]
        a = self._attr_one(trial, [], _fact("1", "T_DUP"))
        self.assertEqual(a.attribution, "injection_gate")
        self.assertEqual(a.matched_memory_id, "m_dup")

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

    def test_trial_id_type_mismatch_joins_events(self):
        """REGRESSION (Subtask 11 follow-up): trial-scoped events carry a
        string trial_id ("0"); the reward event carries an int (0). The
        subscriber must still join them so attribute_misses sees the
        retrieval candidates.

        Before the _norm_tid fix the per-trial buffer was keyed on the
        raw value, so ("r", "0") and ("r", 0) were DIFFERENT keys: the
        reward lookup found an empty event list and the fact that matches
        a retrieved-then-dropped candidate was misattributed to
        write_gate / never_written instead of retrieval_gate. Here the
        fact matches a RETRIEVAL CANDIDATE whose id is not in kept_ids,
        so the correct attribution is retrieval_gate — which is only
        reachable if the str/int events joined."""
        from aios.memory.learner.miss_subscriber import (
            register_miss_subscriber,
        )
        el, d = self._mk_logger()
        register_miss_subscriber(el, scorer=_exact_scorer)
        # Trial-scoped events: string trial_id (as the request envelope
        # stringifies it). A single candidate the similarity gate dropped
        # (kept_ids empty).
        el.log_retrieval(run_id="r", trial_id="0", user_id="u",
                         llm_core="q", query_tokens=5,
                         candidates=[{"id": "cand1", "score": 0.4,
                                      "raw_cosine": None, "text": "CAND_TXT"}],
                         kept_ids=[], threshold=None)
        el.log_injection(run_id="r", trial_id="0", user_id="u",
                         llm_core="q", injected=[])
        # Reward event: int trial_id (as the harness emits it).
        el.log_reward(run_id="r", trial_id=0, user_id="u", llm_core="q",
                      reward_value=2.0, judge_scores={},
                      missing_facts=[_fact("1", "CAND_TXT")])
        rows = self._read(d, "r")
        misses = [x for x in rows if x["event"] == "miss"]
        self.assertEqual(len(misses), 1)
        # The fix joins the str/int events, so the dropped candidate is
        # visible → retrieval_gate (NOT retrieval_miss / never_written).
        self.assertEqual(misses[0]["attribution"], "retrieval_gate")
        self.assertEqual(misses[0]["matched_memory_id"], "cand1")
        el.close()

    def test_real_captured_tuned_trial_attributes_retrieval_gate(self):
        """REGRESSION built from REAL captured events: one tuned-static
        trial (qwen similarity 0.9) replayed through the subscriber.

        The fixture is a verbatim copy of trial 0 of the live
        ``s11_tuned`` run (write/retrieval/injection/response/reward),
        preserving the real str-vs-int ``trial_id`` split and the real
        memory texts + the judge's 12 missing facts. In this trial the
        similarity gate dropped BOTH retrieved candidates (``kept_ids``
        empty, ``injected`` empty), so every fact that matches a
        retrieved candidate is a ``retrieval_gate`` loss.

        Uses the REAL usage-labeler scorer (MiniLM), so this is an
        end-to-end check of the live attribution path. Before the
        _norm_tid fix the reward (int 0) never joined the retrieval
        (str "0"), so these facts were recorded as ``retrieval_miss``
        (matching the stored prior-write set by id) — this test asserts
        the corrected ``retrieval_gate``."""
        from aios.memory.learner.miss_subscriber import (
            register_miss_subscriber,
        )
        fixture = os.path.join(
            os.path.dirname(__file__),
            "_fixtures", "s11_tuned_trial0_events.json",
        )
        with open(fixture, encoding="utf-8") as fh:
            events = json.load(fh)

        el, d = self._mk_logger()
        # No scorer override → the real usage-labeler (MiniLM) scorer.
        register_miss_subscriber(el)
        # Replay the captured events in order through the subscriber,
        # re-emitting each via the matching log_* method so it flows
        # through the real episode-logger notify path.
        for e in events:
            self._replay(el, e)

        run_id = events[0]["run_id"]
        rows = self._read(d, run_id)
        misses = [x for x in rows if x["event"] == "miss"]
        reward = [x for x in rows if x["event"] == "reward"][0]
        # Exactly one miss per missing fact (the invariant).
        self.assertEqual(len(misses), len(reward["missing_facts"]))
        cats = [m["attribution"] for m in misses]
        # The fix: at least some facts attribute to retrieval_gate (the
        # similarity gate dropped the candidates). On the pre-fix tree
        # NONE do (the events never joined) — so this assertion fails
        # before the fix and passes after.
        self.assertIn("retrieval_gate", cats)
        # And none should be retrieval_miss here: every stored memory was
        # a retrieval candidate this trial, so a stored-but-not-candidate
        # loss is impossible.
        self.assertNotIn("retrieval_miss", cats)
        # Every emitted category is valid.
        for c in cats:
            self.assertIn(c, ATTRIBUTION_CATEGORIES)
        el.close()

    @staticmethod
    def _replay(el, e):
        """Re-emit a captured event dict via the matching log_* method."""
        etype = e.get("event")
        common = dict(run_id=e.get("run_id"), trial_id=e.get("trial_id"),
                      user_id=e.get("user_id"), llm_core=e.get("llm_core"))
        if etype == "write":
            el.log_write(**common, memory_type=e.get("memory_type"),
                         gate=e.get("gate"), threshold=e.get("threshold"),
                         max_sim=e.get("max_sim"),
                         decision=e.get("decision"),
                         memory_id=e.get("memory_id"),
                         content_tokens=e.get("content_tokens", 0),
                         extraction_tokens=e.get("extraction_tokens"),
                         memory_text=e.get("memory_text"))
        elif etype == "retrieval":
            el.log_retrieval(**common,
                             query_tokens=e.get("query_tokens", 0),
                             candidates=e.get("candidates") or [],
                             kept_ids=e.get("kept_ids") or [],
                             threshold=e.get("threshold"))
        elif etype == "injection":
            el.log_injection(**common, injected=e.get("injected") or [],
                             redundancy_drops=e.get("redundancy_drops"),
                             redundancy_pairwise=e.get("redundancy_pairwise"),
                             memory_block_text=e.get("memory_block_text", ""),
                             memory_block_tokens=e.get(
                                 "memory_block_tokens", 0))
        elif etype == "response":
            el.log_response(**common,
                            response_text=e.get("response_text", ""),
                            model=e.get("model"),
                            provider_prompt_tokens=e.get(
                                "provider_prompt_tokens"),
                            provider_completion_tokens=e.get(
                                "provider_completion_tokens"))
        elif etype == "reward":
            el.log_reward(**common, reward_value=e.get("reward_value"),
                          judge_scores=e.get("judge_scores") or {},
                          missing_facts=e.get("missing_facts") or [])

    def test_norm_tid_safety_net_joins_raw_old_log_events(self):
        """The logger now writes string trial_ids at the source, so events
        that pass through it always join. The subscriber's own _norm_tid
        stays as a safety net for events replayed RAW from a log written
        before that change (int reward vs string retrieval) — fed here
        straight to on_event, bypassing the logger's normalization."""
        from aios.memory.learner.miss_subscriber import (
            MissAttributionSubscriber,
        )
        el, d = self._mk_logger()
        sub = MissAttributionSubscriber(el, scorer=_exact_scorer)
        sub.on_event({"event": "retrieval", "run_id": "r", "trial_id": "0",
                      "user_id": "u",
                      "candidates": [{"id": "cand1", "text": "CAND_TXT"}],
                      "kept_ids": []})
        sub.on_event({"event": "reward", "run_id": "r", "trial_id": 0,
                      "user_id": "u",
                      "missing_facts": [_fact("1", "CAND_TXT")]})
        misses = [x for x in self._read(d, "r") if x["event"] == "miss"]
        self.assertEqual(len(misses), 1)
        self.assertEqual(misses[0]["attribution"], "retrieval_gate")
        self.assertEqual(misses[0]["trial_id"], "0")
        el.close()

    def test_miss_event_carries_value_evidence(self):
        """A fact whose sentence does not match but whose value is in the
        dropped candidate: the miss event records the value rule."""
        from aios.memory.learner.miss_subscriber import (
            register_miss_subscriber,
        )
        el, d = self._mk_logger()
        register_miss_subscriber(el, scorer=_exact_scorer)
        el.log_retrieval(run_id="r", trial_id="0", user_id="u",
                         llm_core="q", query_tokens=5,
                         candidates=[{"id": "p1", "score": 0.4,
                                      "raw_cosine": None,
                                      "text": _PROFILE_JSON}],
                         kept_ids=[], threshold=None)
        el.log_reward(run_id="r", trial_id=0, user_id="u", llm_core="q",
                      reward_value=2.0, judge_scores={},
                      missing_facts=[_JIRA_FACT])
        [m] = [x for x in self._read(d, "r") if x["event"] == "miss"]
        self.assertEqual(m["attribution"], "retrieval_gate")
        self.assertEqual(m["match_rule"], "value")
        self.assertEqual(m["fact_value"], "Jira")
        self.assertEqual(m["matched_memory_id"], "p1")
        self.assertIsInstance(m["trial_id"], str)
        el.close()


_PROFILE_JSON = (
    '{"user_name": "Emily Chen", "preferred_tools": ["Visual Studio Code", '
    '"Jira", "GitHub"], "preferred_language": "Python"}'
)
_JIRA_FACT = {"fact_id": "j", "text": "The user prefers the tool Jira.",
              "category": "profile_tool", "value": "Jira"}


class ValueMatchTest(unittest.TestCase):
    """Value matching (Subtask 11 follow-up): a templated fact sentence
    scored against raw JSON loses its lexical overlap to the template
    words, so a fact whose VALUE is stored fell to never_written. The
    exact-match scorer never matches these sentences, so every match
    below can only come from the value rule."""

    def _attr(self, stored_text, fact):
        prior = [{"event": "write", "decision": "admit",
                  "memory_id": "p1", "memory_text": stored_text}]
        [res] = attribute_misses(
            [], prior, [fact], scorer=_exact_scorer,
            semantic_threshold=0.7, lexical_threshold=0.35)
        return res

    def test_sentence_fails_value_succeeds(self):
        # Without the value the sentence alone finds nothing ...
        no_value = {k: v for k, v in _JIRA_FACT.items() if k != "value"}
        self.assertEqual(
            self._attr(_PROFILE_JSON, no_value).attribution, "never_written")
        # ... with it, the stored profile memory matches.
        res = self._attr(_PROFILE_JSON, _JIRA_FACT)
        self.assertEqual(res.attribution, "retrieval_miss")
        self.assertEqual(res.matched_memory_id, "p1")
        self.assertEqual(res.match_rule, "value")
        self.assertEqual(res.fact_value, "Jira")
        self.assertEqual(res.matched_text, _PROFILE_JSON)
        self.assertEqual(res.to_event()["match_rule"], "value")

    def test_value_inside_longer_word_does_not_match(self):
        # "Git" appears only inside "GitHub" → not a whole-word match.
        fact = {"fact_id": "g", "text": "The user prefers the tool Git.",
                "category": "profile_tool", "value": "Git"}
        res = self._attr(_PROFILE_JSON, fact)
        self.assertEqual(res.attribution, "never_written")
        self.assertIsNone(res.match_rule)
        self.assertIsNone(res.matched_memory_id)

    def test_value_is_case_insensitive_whole_word(self):
        fact = dict(_JIRA_FACT, value="jira")
        self.assertEqual(self._attr("tickets live in JIRA.", fact).match_rule,
                         "value")

    def test_multi_word_value_exact_substring(self):
        fact = {"fact_id": "w",
                "text": "The user's current project is Weather Forecasting "
                        "App.",
                "category": "task_project",
                "value": "Weather Forecasting App"}
        hit = self._attr('{"current_project": "weather  forecasting app"}',
                         fact)
        self.assertEqual(hit.match_rule, "value")
        # Same words, different order → no exact substring → no match.
        miss = self._attr('{"current_project": "Forecasting Weather App"}',
                          fact)
        self.assertEqual(miss.attribution, "never_written")

    def test_very_short_value_is_not_value_matched(self):
        fact = {"fact_id": "go",
                "text": "The user's preferred programming language is Go.",
                "category": "profile_language", "value": "Go"}
        self.assertEqual(
            self._attr("we should go ahead with the plan", fact).attribution,
            "never_written")

    def test_sentence_match_records_its_rule_and_outranks_value(self):
        sentence = _JIRA_FACT["text"]
        prior = [
            {"event": "write", "decision": "admit", "memory_id": "byvalue",
             "memory_text": _PROFILE_JSON},
            {"event": "write", "decision": "admit", "memory_id": "bytext",
             "memory_text": sentence},
        ]
        [res] = attribute_misses(
            [], prior, [_JIRA_FACT], scorer=_exact_scorer,
            semantic_threshold=0.7, lexical_threshold=0.35)
        self.assertEqual(res.matched_memory_id, "bytext")
        self.assertEqual(res.match_rule, "semantic")

    def test_derive_fact_value_from_category_template(self):
        from aios.memory.learner.attribution import derive_fact_value
        cases = [
            ("profile_name", "The user's name is Emily Chen.", "Emily Chen"),
            ("profile_tool", "The user prefers the tool Node.js.", "Node.js"),
            ("profile_language",
             "The user's preferred programming language is Python.",
             "Python"),
            ("profile_style", "The user prefers a casual response style.",
             "casual"),
            ("task_project",
             "The user's current project is Weather Forecasting App.",
             "Weather Forecasting App"),
            ("task_experiment",
             "The user's active experiment is Cache warmup.", "Cache warmup"),
            ("task_blocker", "The user is blocked by: API rate limits",
             "API rate limits"),
            ("task_next_step",
             "The user's next step is: Conduct performance testing",
             "Conduct performance testing"),
        ]
        for category, text, value in cases:
            self.assertEqual(derive_fact_value(text, category), value)
        self.assertIsNone(derive_fact_value("free text", "profile_tool"))
        self.assertIsNone(derive_fact_value("The user's name is X.", "decoy"))


def _template_overlap_scorer(fact_text, cand_text):
    """Lexical = share of the FACT's words found in the candidate (a
    stand-in for the labeler's distinctive-token overlap); semantic 0."""
    import re
    words = set(re.findall(r"[a-z]+", fact_text.lower()))
    cand = set(re.findall(r"[a-z]+", cand_text.lower()))
    return (0.0, len(words & cand) / len(words) if words else 0.0)


class ConversationMatchTest(unittest.TestCase):
    """A conversation memory stores the user's query verbatim, which
    shares the fact template's own words. In s11_tuned 8 next-step facts
    were attributed to a conversation that never mentioned them: the only
    overlap was "user" / "next" / "step" from the query."""

    # Real text shape: the s11_tuned trial-0 conversation memory.
    CONV = ("User: What's the highest-impact next step I should take given "
            "my current workload and priorities?\nAssistant: Hello! To "
            "provide you with the most impactful next step, I need to "
            "consider a few details about your current workload.")
    FACT = {"fact_id": "n", "category": "task_next_step",
            "text": "The user's next step is: Conduct user experience tests",
            "value": "Conduct user experience tests"}

    def _attr(self, events, prior, fact=None, scorer=_template_overlap_scorer):
        [res] = attribute_misses(
            events, prior, [fact or self.FACT], scorer=scorer,
            semantic_threshold=0.7, lexical_threshold=0.35)
        return res

    def _retrieval(self, text):
        return [{"event": "retrieval", "kept_ids": [],
                 "candidates": [{"id": "c1", "text": text}]}]

    def test_template_words_do_not_match_a_conversation(self):
        prior = [{"event": "write", "decision": "admit", "memory_id": "c1",
                  "memory_type": "conversation", "memory_text": self.CONV}]
        # The scorer clears the lexical threshold on template words alone.
        self.assertGreaterEqual(
            _template_overlap_scorer(self.FACT["text"], self.CONV)[1], 0.35)
        res = self._attr(self._retrieval(self.CONV), prior)
        self.assertEqual(res.attribution, "never_written")

    def test_conversation_recognized_by_shape_without_a_write_event(self):
        res = self._attr(self._retrieval(self.CONV), [])
        self.assertEqual(res.attribution, "never_written")

    def test_same_overlap_still_matches_a_non_conversation_memory(self):
        text = '{"next_steps": ["the user picks the next step"]}'
        prior = [{"event": "write", "decision": "admit", "memory_id": "c1",
                  "memory_type": "task_context", "memory_text": text}]
        res = self._attr(self._retrieval(text), prior)
        self.assertEqual(res.attribution, "retrieval_gate")
        self.assertEqual(res.match_rule, "lexical")

    def test_conversation_still_matches_by_value(self):
        conv = self.CONV + " You should conduct user experience tests first."
        res = self._attr(self._retrieval(conv), [])
        self.assertEqual(res.attribution, "retrieval_gate")
        self.assertEqual(res.match_rule, "value")

    def test_conversation_still_matches_semantically(self):
        res = self._attr(self._retrieval(self.CONV), [],
                         scorer=lambda f, c: (0.9, 0.95))
        self.assertEqual(res.attribution, "retrieval_gate")
        self.assertEqual(res.match_rule, "semantic")

    def test_rejected_conversation_write_is_not_matched_lexically(self):
        trial = [{"event": "write", "decision": "reject", "memory_id": None,
                  "memory_type": "conversation",
                  "memory_text": "what next step should the user take"}]
        self.assertEqual(self._attr(trial, []).attribution, "never_written")


if __name__ == "__main__":
    unittest.main(verbosity=2)

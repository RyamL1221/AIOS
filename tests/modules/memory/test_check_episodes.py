"""Tests for the episode-log invariant checker (Subtask 9).

A synthetic GOOD log (for each gate mode) passes every check. Then, for
each invariant, a log that breaks exactly that one invariant fails on
exactly that check and no other — proving the checks are independent and
each violation is caught individually.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_check_episodes.py
"""
from __future__ import annotations

import os
import sys
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from scripts.check_episodes import (  # noqa: E402
    check_events,
    REQUIRED_EVENTS,
)


# --------------------------------------------------------------------------
# Synthetic log builders
# --------------------------------------------------------------------------
def _common(trial_id, user="u1", run="r", llm="qwen2.5:7b"):
    return {"run_id": run, "trial_id": trial_id, "user_id": user,
            "llm_core": llm}


def good_log(mode: str, n_trials: int = 2, user: str = "u1"):
    """Build a synthetic episode log that satisfies every invariant for
    ``mode``. store_count grows monotonically across trials."""
    gated = mode in ("static", "linucb")
    native = mode == "native"
    events = []
    stored = 0
    for t in range(n_trials):
        tid = str(t)
        # write (one per memory_type) — gate signals depend on mode.
        for mtype in ("profile", "task_context", "conversation"):
            ext = {"prompt_tokens": 7600, "provider": {"total_tokens": 50}} \
                if native else None
            events.append({
                **_common(tid, user), "event": "write",
                "memory_type": mtype, "gate": "novelty",
                "threshold": 0.9 if gated else None,
                "max_sim": 0.5 if gated else None,
                "decision": "admit", "memory_id": f"{tid}-{mtype}",
                "content_tokens": 20,
                "extraction_tokens": ext,
            })
            stored += 1
        events.append({
            **_common(tid, user), "event": "retrieval",
            "query_tokens": 10, "candidates": [], "kept_ids": [],
            "threshold": 0.5 if gated else None,
        })
        events.append({
            **_common(tid, user), "event": "injection",
            "injected": [{"id": "m1", "text": "hi"}],
            "redundancy_drops": [] if gated else None,
            "redundancy_pairwise": [] if gated else None,
            "memory_block_text": "hi", "memory_block_tokens": 2,
        })
        events.append({
            **_common(tid, user), "event": "response",
            "response_text": "ok", "model": "qwen2.5:7b",
            "provider_prompt_tokens": 100,
            "provider_completion_tokens": 50,
        })
        events.append({
            **_common(tid, user), "event": "usage",
            "labels": [{"memory_id": "m1", "semantic": 0.8,
                        "lexical": 0.1, "used": True}],
            "semantic_threshold": 0.7, "lexical_threshold": 0.35,
            "labeler_version": "v1",
        })
        # reward arrives from the harness path as an int trial_id.
        events.append({
            **_common(t, user), "event": "reward",
            "reward_value": 4.0,
            "judge_scores": {"profile_usage_score": 4,
                             "task_usage_score": 5,
                             "integration_score": 3},
            "missing_facts": [],
        })
        events.append({
            **_common(t, user), "event": "store_count",
            "stored_count": stored,
        })
    return events


# --------------------------------------------------------------------------
# Good-log tests
# --------------------------------------------------------------------------
class GoodLogPassesTest(unittest.TestCase):
    def test_good_log_passes_every_mode(self):
        for mode in ("none", "static", "linucb", "native"):
            report = check_events(good_log(mode), mode)
            self.assertTrue(
                report.ok,
                f"mode {mode} good log should pass; failures: "
                + "; ".join(f"{r.name}:{r.detail}"
                            for r in report.results if not r.passed),
            )
            # Every registered check ran.
            names = {r.name for r in report.results}
            for expected in (
                "required_events", "write_gate_signal", "redundancy_detail",
                "extraction_tokens", "response_tokens", "reward_range",
                "store_count_monotonic", "miss_events",
            ):
                self.assertIn(expected, names)


# --------------------------------------------------------------------------
# One-violation-at-a-time tests. Each mutates a good log to break exactly
# one invariant and asserts THAT check fails and all others pass.
# --------------------------------------------------------------------------
class SingleViolationCaughtTest(unittest.TestCase):
    def _assert_only(self, events, mode, failing_check):
        report = check_events(events, mode)
        failed = {r.name for r in report.results if not r.passed}
        self.assertEqual(
            failed, {failing_check},
            f"expected only {failing_check!r} to fail, got {failed}",
        )

    def test_missing_required_event(self):
        # Drop the reward event of trial 0 → required_events fails only.
        events = good_log("static")
        events = [e for e in events
                  if not (e.get("event") == "reward"
                          and str(e.get("trial_id")) == "0")]
        self._assert_only(events, "static", "required_events")

    def test_usage_not_required_when_injection_empty(self):
        # A trial that injected NOTHING legitimately has no usage event
        # (the labeler has nothing to label) — this must PASS.
        events = good_log("static")
        # Empty trial 0's injection and drop its usage event.
        for e in events:
            if e.get("event") == "injection" and str(e.get("trial_id")) == "0":
                e["injected"] = []
        events = [e for e in events
                  if not (e.get("event") == "usage"
                          and str(e.get("trial_id")) == "0")]
        report = check_events(events, "static")
        self.assertTrue(
            report.ok,
            "a trial with an empty injection and no usage event must pass; "
            + "; ".join(f"{r.name}:{r.detail}"
                        for r in report.results if not r.passed),
        )

    def test_usage_still_required_when_injection_nonempty(self):
        # Non-empty injection but missing usage → required_events fails.
        events = good_log("static")
        events = [e for e in events
                  if not (e.get("event") == "usage"
                          and str(e.get("trial_id")) == "0")]
        self._assert_only(events, "static", "required_events")

    def test_write_gate_signal_null_under_static(self):
        # Static expects non-null max_sim/threshold; null one of them.
        events = good_log("static")
        for e in events:
            if e.get("event") == "write":
                e["max_sim"] = None
                break
        self._assert_only(events, "static", "write_gate_signal")

    def test_write_gate_signal_nonnull_under_none(self):
        # None expects null; set one write's signals non-null.
        events = good_log("none")
        for e in events:
            if e.get("event") == "write":
                e["max_sim"] = 0.5
                e["threshold"] = 0.9
                break
        self._assert_only(events, "none", "write_gate_signal")

    def test_redundancy_detail_null_under_linucb(self):
        # LinUCB expects a list; null one injection's redundancy_pairwise.
        events = good_log("linucb")
        for e in events:
            if e.get("event") == "injection":
                e["redundancy_pairwise"] = None
                break
        self._assert_only(events, "linucb", "redundancy_detail")

    def test_redundancy_detail_nonnull_under_native(self):
        # Native expects null; set one injection's redundancy_pairwise.
        events = good_log("native")
        for e in events:
            if e.get("event") == "injection":
                e["redundancy_pairwise"] = []
                break
        self._assert_only(events, "native", "redundancy_detail")

    def test_extraction_tokens_present_outside_native(self):
        # Static must have no extraction tokens; add some to one write.
        events = good_log("static")
        for e in events:
            if e.get("event") == "write":
                e["extraction_tokens"] = {"prompt_tokens": 100}
                break
        self._assert_only(events, "static", "extraction_tokens")

    def test_extraction_tokens_absent_in_native(self):
        # Native must have extraction tokens; strip them from all writes.
        events = good_log("native")
        for e in events:
            if e.get("event") == "write":
                e["extraction_tokens"] = None
        self._assert_only(events, "native", "extraction_tokens")

    def test_response_tokens_zero(self):
        events = good_log("static")
        for e in events:
            if e.get("event") == "response":
                e["provider_prompt_tokens"] = 0
                e["provider_completion_tokens"] = 0
                break
        self._assert_only(events, "static", "response_tokens")

    def test_reward_out_of_range(self):
        events = good_log("static")
        for e in events:
            if e.get("event") == "reward":
                e["reward_value"] = 9.0  # > JUDGE_MAX
                break
        self._assert_only(events, "static", "reward_range")

    def test_reward_judge_score_out_of_range(self):
        events = good_log("static")
        for e in events:
            if e.get("event") == "reward":
                e["judge_scores"]["integration_score"] = 0  # < JUDGE_MIN
                break
        self._assert_only(events, "static", "reward_range")

    def test_store_count_decreases(self):
        # Make the last trial's store_count drop below the previous.
        events = good_log("static", n_trials=3)
        scs = [e for e in events if e.get("event") == "store_count"]
        scs[-1]["stored_count"] = 1  # below earlier counts
        self._assert_only(events, "static", "store_count_monotonic")


class ModeValidationTest(unittest.TestCase):
    def test_bad_mode_raises(self):
        with self.assertRaises(ValueError):
            check_events(good_log("none"), "bogus")


def _add_miss_facts_and_events(events, trial_id, n_facts, n_miss,
                               attribution="write_gate"):
    """Set trial ``trial_id``'s reward to have ``n_facts`` missing facts
    and append ``n_miss`` miss events for it."""
    for e in events:
        if e.get("event") == "reward" and str(e.get("trial_id")) == trial_id:
            e["missing_facts"] = [
                {"fact_id": f"f{i}", "text": f"fact {i}",
                 "category": "profile_name"}
                for i in range(n_facts)
            ]
    for i in range(n_miss):
        events.append({
            "run_id": "r", "trial_id": trial_id, "user_id": "u1",
            "llm_core": "qwen2.5:7b", "event": "miss",
            "fact_id": f"f{i}", "fact_text": f"fact {i}",
            "fact_category": "profile_name", "attribution": attribution,
            "matched_memory_id": "m", "match_score": 0.9,
        })
    return events


class MissEventsCheckTest(unittest.TestCase):
    """The Subtask-11 miss_events invariant: a reward with N missing facts
    has exactly N valid miss events (and judge-off runs pass trivially)."""

    def _only_failed(self, events, mode):
        report = check_events(events, mode)
        return {r.name for r in report.results if not r.passed}

    def test_judge_off_passes(self):
        # good_log has missing_facts=[] and no miss events → trivially ok.
        report = check_events(good_log("static"), "static")
        self.assertTrue(report.ok)
        me = [r for r in report.results if r.name == "miss_events"][0]
        self.assertTrue(me.passed)

    def test_matching_miss_events_pass(self):
        events = good_log("static")
        _add_miss_facts_and_events(events, "0", n_facts=2, n_miss=2)
        report = check_events(events, "static")
        self.assertTrue(
            report.ok,
            "; ".join(f"{r.name}:{r.detail}"
                      for r in report.results if not r.passed),
        )

    def test_too_few_miss_events_fails_only_miss(self):
        events = good_log("static")
        _add_miss_facts_and_events(events, "0", n_facts=2, n_miss=1)
        self.assertEqual(self._only_failed(events, "static"), {"miss_events"})

    def test_too_many_miss_events_fails_only_miss(self):
        events = good_log("static")
        _add_miss_facts_and_events(events, "0", n_facts=1, n_miss=2)
        self.assertEqual(self._only_failed(events, "static"), {"miss_events"})

    def test_invalid_attribution_fails_only_miss(self):
        events = good_log("static")
        _add_miss_facts_and_events(events, "0", n_facts=1, n_miss=1,
                                   attribution="bogus_category")
        self.assertEqual(self._only_failed(events, "static"), {"miss_events"})

    def test_miss_without_missing_facts_fails(self):
        # A miss event but the reward reported zero missing facts.
        events = good_log("static")
        _add_miss_facts_and_events(events, "0", n_facts=0, n_miss=1)
        self.assertEqual(self._only_failed(events, "static"), {"miss_events"})


if __name__ == "__main__":
    unittest.main(verbosity=2)

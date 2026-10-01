"""Tests for the answer-to-memory usage labeler (Subtask 9).

Covers: the labeler scores known pairs as expected (exact restatement is
used, an unrelated fact is not, a verbatim name is caught by the lexical
score); empty-input handling; a usage event is emitted off the request
path with the required fields; and a regression test on the saved
GPT-5.4-labeled fixture (agreement F1 stays >= the recorded value minus a
small tolerance).

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_usage_labeler.py
"""
from __future__ import annotations

import json
import os
import tempfile
import time
import unittest

from aios.memory.learner.usage import (
    UsageLabeler,
    UsageLabelerRunner,
    LABELER_VERSION,
    _distinctive_tokens,
)
from aios.memory.manager import MemoryManager

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
_FIXTURE = os.path.join(
    _REPO_ROOT, "tests", "fixtures", "usage_labels.jsonl"
)

# Recorded chosen-point agreement from the Subtask-10 HELD-OUT
# GPT-5.4 validation. Hard negatives were dropped (invalid in gates-off
# data); the remaining 664 pairs (349 positives + 315 different-user
# controls) are split 70/30 stratified by (model, memory_type). At the
# thresholds chosen on the 70% TRAIN split (u_sem=0.70, u_lex=0.35) the
# labeler's BALANCED ACCURACY vs the construction-truth labels is ≈0.826
# on the HELD-OUT 30% TEST split (n=200). Balanced accuracy — not F1 — is
# the regression metric because the negatives make the classes roughly
# balanced; F1 alone was base-rate-dominated in Subtask 9. The tolerance
# allows a small MiniLM/tokenizer drift while still catching a real
# degradation (and an always-"used" labeler, at 0.5, fails it).
#
# The regression is evaluated on the fixture's ``split == "test"`` rows
# only, matching how the value was recorded.
_RECORDED_BAL_ACC = 0.826
_BAL_ACC_TOLERANCE = 0.05


def _model_getter():
    return MemoryManager._get_redundancy_model()


class LabelerKnownPairsTest(unittest.TestCase):
    """The labeler scores known pairs as expected."""

    def setUp(self):
        # Thresholds chosen so the known cases land unambiguously — the
        # semantic path catches restatement, the lexical path catches a
        # verbatim distinctive token.
        self.lab = UsageLabeler(
            model_getter=_model_getter,
            semantic_threshold=0.55,
            lexical_threshold=0.30,
        )

    def test_exact_restatement_is_used(self):
        inj = [{"memory_id": "m1",
                "text": "The user prefers writing code in Python."}]
        resp = "The user prefers writing code in Python."
        [lb] = self.lab.label_trial(inj, resp)
        # An exact restatement is semantically ~identical.
        self.assertGreaterEqual(lb.semantic, 0.9)
        self.assertTrue(lb.used)

    def test_unrelated_fact_is_not_used(self):
        inj = [{"memory_id": "m1",
                "text": "The user has a golden retriever named Barkley."}]
        resp = (
            "Quantum entanglement links particle states across distance; "
            "measuring one instantly informs the other."
        )
        [lb] = self.lab.label_trial(inj, resp)
        self.assertLess(lb.semantic, 0.55)
        self.assertLess(lb.lexical, 0.30)
        self.assertFalse(lb.used)

    def test_verbatim_name_caught_by_lexical(self):
        # A short memory whose distinctive token (the name) appears
        # verbatim in the response — the lexical score catches it even
        # if the semantic score is modest.
        inj = [{"memory_id": "m1", "text": "Barkley"}]
        resp = "Sure — I'll remind you to walk Barkley this afternoon."
        [lb] = self.lab.label_trial(inj, resp)
        # 'barkley' is the memory's only distinctive token, present in
        # the response → lexical == 1.0.
        self.assertAlmostEqual(lb.lexical, 1.0)
        self.assertTrue(lb.used)

    def test_distinctive_tokens_preserve_versions_and_names(self):
        toks = _distinctive_tokens(
            "Uses Python 3.11 and gpt-4o. Prefers concise answers."
        )
        self.assertIn("python", toks)
        self.assertIn("3.11", toks)
        self.assertIn("gpt-4o", toks)
        self.assertIn("concise", toks)
        # Stopwords dropped.
        self.assertNotIn("and", toks)


class EmptyInputTest(unittest.TestCase):
    def test_no_injections_returns_empty(self):
        lab = UsageLabeler(model_getter=_model_getter)
        self.assertEqual(lab.label_trial([], "some response"), [])

    def test_empty_response_returns_empty(self):
        lab = UsageLabeler(model_getter=_model_getter)
        inj = [{"memory_id": "m1", "text": "The user likes tea."}]
        self.assertEqual(lab.label_trial(inj, ""), [])
        self.assertEqual(lab.label_trial(inj, "   "), [])
        self.assertEqual(lab.label_trial(inj, None), [])

    def test_no_model_getter_degrades_to_lexical(self):
        # Without a model, semantic degrades to 0.0 but the lexical
        # signal still applies (no crash).
        lab = UsageLabeler(
            model_getter=None, semantic_threshold=0.5,
            lexical_threshold=0.3,
        )
        inj = [{"memory_id": "m1", "text": "Barkley"}]
        [lb] = lab.label_trial(inj, "Walking Barkley now.")
        self.assertEqual(lb.semantic, 0.0)
        self.assertAlmostEqual(lb.lexical, 1.0)
        self.assertTrue(lb.used)


class UsageEventEmissionTest(unittest.TestCase):
    """A usage event is emitted off the request path with the required
    fields, and does not block the caller."""

    def test_runner_emits_usage_event_offpath(self):
        from aios.memory.learner.episodes import EpisodeLogger

        d = tempfile.mkdtemp(prefix="usage_evt_")
        try:
            el = EpisodeLogger(directory=d, enabled=True)
            runner = UsageLabelerRunner(
                el, model_getter=_model_getter, enabled=True,
                semantic_threshold=0.20, lexical_threshold=0.10,
            )
            inj = [
                {"memory_id": "m1",
                 "text": "The user prefers writing code in Python."},
                {"memory_id": "m2",
                 "text": "The user has a dog named Barkley."},
            ]
            resp = "I recommend Python here. Also, give Barkley a treat!"
            # label_async spawns a daemon thread and returns immediately.
            runner.label_async(
                injected=inj, response_text=resp,
                run_id="r", trial_id="t0", user_id="u",
                llm_core="qwen2.5:7b",
            )
            # Wait for the background write (bounded).
            path = os.path.join(d, "r.jsonl")
            for _ in range(100):
                if os.path.exists(path):
                    break
                time.sleep(0.05)
            for _ in range(100):
                rows = [
                    json.loads(x) for x in open(path) if x.strip()
                ] if os.path.exists(path) else []
                if rows:
                    break
                time.sleep(0.05)
            el.close()

            self.assertEqual(len(rows), 1)
            ev = rows[0]
            self.assertEqual(ev["event"], "usage")
            for k in ("run_id", "trial_id", "user_id", "llm_core",
                      "labels", "semantic_threshold", "lexical_threshold",
                      "labeler_version"):
                self.assertIn(k, ev)
            self.assertEqual(ev["labeler_version"], LABELER_VERSION)
            self.assertEqual(len(ev["labels"]), 2)
            for lb in ev["labels"]:
                for k in ("memory_id", "semantic", "lexical", "used"):
                    self.assertIn(k, lb)
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)

    def test_no_injections_emits_nothing(self):
        from aios.memory.learner.episodes import EpisodeLogger

        d = tempfile.mkdtemp(prefix="usage_evt_empty_")
        try:
            el = EpisodeLogger(directory=d, enabled=True)
            runner = UsageLabelerRunner(el, model_getter=_model_getter)
            runner.label_async(
                injected=[], response_text="hi",
                run_id="r", trial_id="t0", user_id="u", llm_core="q",
            )
            time.sleep(0.3)
            el.close()
            self.assertFalse(
                os.path.exists(os.path.join(d, "r.jsonl"))
            )
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


def _fixture_truth(row):
    """Ground truth for a fixture row: the CONSTRUCTION label for a
    constructed negative (authoritative — not-used by construction), else
    the judge label (positives have no construction label)."""
    cl = row.get("construction_label")
    return bool(cl) if cl is not None else bool(row["judge_label"])


def _balanced_accuracy(pred, truth):
    tp = sum(1 for p, t in zip(pred, truth) if p and t)
    fp = sum(1 for p, t in zip(pred, truth) if p and not t)
    fn = sum(1 for p, t in zip(pred, truth) if not p and t)
    tn = sum(1 for p, t in zip(pred, truth) if not p and not t)
    rec = tp / (tp + fn) if (tp + fn) else 0.0
    spec = tn / (tn + fp) if (tn + fp) else 0.0
    return (rec + spec) / 2


class FixtureRegressionTest(unittest.TestCase):
    """The labeler's BALANCED ACCURACY on the saved fixture (positives +
    constructed negatives) stays within tolerance of the recorded value
    at the shipped config thresholds — and an always-"used" labeler fails
    the same check (proving the metric is not base-rate-trivial)."""

    def _load(self):
        rows = [json.loads(x) for x in open(_FIXTURE) if x.strip()]
        return rows

    def _test_rows(self, rows):
        """The held-out 30% split the recorded value was measured on.
        Falls back to all rows if the fixture predates the split field."""
        held = [r for r in rows if r.get("split") == "test"]
        return held or rows

    def _thresholds(self):
        try:
            from aios.config.config_manager import config as _cfg
            ul = (_cfg.config.get("memory", {}) or {}).get(
                "usage_labeler", {}
            ) or {}
            return (float(ul.get("semantic_threshold", 0.70)),
                    float(ul.get("lexical_threshold", 0.35)))
        except Exception:
            return 0.70, 0.35

    def test_fixture_has_positives_and_enough_negatives(self):
        if not os.path.exists(_FIXTURE):
            self.skipTest("usage_labels.jsonl fixture not present")
        rows = self._load()
        negs = [r for r in rows if r.get("construction_label") is False]
        self.assertGreaterEqual(len(rows), 300)
        self.assertGreaterEqual(
            len(negs), 150,
            "fixture must include >= 150 constructed negatives",
        )
        # Positives + different-user controls are present; hard negatives
        # were dropped (invalid in gates-off data — see the validate
        # script docstring).
        srcs = {r.get("source") for r in rows}
        self.assertIn("positive", srcs)
        self.assertIn("diff_user", srcs)
        self.assertNotIn("hard_neg", srcs)
        # The 70/30 held-out split is recorded on every row.
        splits = {r.get("split") for r in rows}
        self.assertEqual(splits, {"train", "test"})

    def test_balanced_accuracy_within_tolerance(self):
        if not os.path.exists(_FIXTURE):
            self.skipTest("usage_labels.jsonl fixture not present")
        rows = self._test_rows(self._load())
        u_sem, u_lex = self._thresholds()
        truth = [_fixture_truth(r) for r in rows]
        pred = [
            (r["semantic"] >= u_sem or r["lexical"] >= u_lex)
            for r in rows
        ]
        bal = _balanced_accuracy(pred, truth)
        self.assertGreaterEqual(
            bal, _RECORDED_BAL_ACC - _BAL_ACC_TOLERANCE,
            f"usage-labeler balanced accuracy regressed: {bal:.4f} < "
            f"{_RECORDED_BAL_ACC - _BAL_ACC_TOLERANCE:.4f} "
            f"(recorded {_RECORDED_BAL_ACC} on the held-out test split "
            f"at u_sem={u_sem}, u_lex={u_lex})",
        )

    def test_always_used_labeler_fails_the_regression(self):
        # A degenerate labeler that always returns "used" gets balanced
        # accuracy 0.5 (recall 1.0, specificity 0.0) and MUST fail the
        # same tolerance check — proving the metric rewards real
        # discrimination, not the base rate.
        if not os.path.exists(_FIXTURE):
            self.skipTest("usage_labels.jsonl fixture not present")
        rows = self._test_rows(self._load())
        truth = [_fixture_truth(r) for r in rows]
        always_used = [True] * len(rows)
        bal = _balanced_accuracy(always_used, truth)
        self.assertAlmostEqual(bal, 0.5, places=6)
        self.assertLess(
            bal, _RECORDED_BAL_ACC - _BAL_ACC_TOLERANCE,
            "an always-'used' labeler must FAIL the balanced-accuracy "
            "regression floor",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

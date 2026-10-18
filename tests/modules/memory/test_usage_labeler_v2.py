"""Tests for usage labeler v2 (Subtask 15): memory-specific features,
config, the runner's usage event and the injector's context texts."""
import json
import os
import shutil
import tempfile
import time
import unittest

from aios.memory.learner.episodes import EpisodeLogger
from aios.memory.learner.usage import (
    LABELER_VERSION_V2,
    UsageLabeler,
    UsageLabelerRunner,
    semantic_margins,
    specific_tokens,
)
from aios.memory.manager import MemoryManager

QUERY = "What should I focus on next for the Atlas project?"
SHARED = ("User: What should I focus on next?\nAssistant: Prioritize the "
          "Atlas data pipeline and document the benchmark results.")
DUP = ("User: What should I do today?\nAssistant: Prioritize the Atlas "
       "data pipeline and document the benchmark results.")
UNIQUE = ("Current task context: Blockers: the Redis cluster migration "
          "is stalled on a Terraform permissions error.")


def _labeler(version=LABELER_VERSION_V2, **kw):
    return UsageLabeler(model_getter=MemoryManager._get_redundancy_model,
                        semantic_threshold=0.70, lexical_threshold=0.35,
                        version=version, **kw)


class FeatureTest(unittest.TestCase):

    def test_specific_tokens_drop_shared_query_and_template_tokens(self):
        spec = specific_tokens(UNIQUE, [SHARED], QUERY)
        self.assertIn("redis", spec)
        self.assertIn("terraform", spec)
        for tok in ("current", "task", "context", "blockers"):
            self.assertNotIn(tok, spec)          # formatter template
        self.assertEqual(specific_tokens(SHARED, [DUP], QUERY) & {
            "atlas", "pipeline", "benchmark"}, set())

    def test_sentence_margin_is_zero_when_another_memory_explains(self):
        import numpy as np
        sents = np.array([[1.0, 0.0], [0.0, 1.0]])
        mem = np.array([[1.0, 0.0]])
        best, mg, ms = semantic_margins(mem, np.array([[1.0, 0.0]]), sents)
        self.assertAlmostEqual(best, 1.0)
        self.assertAlmostEqual(ms, 0.0)
        best, mg, ms = semantic_margins(mem, np.array([[0.0, 1.0]]), sents)
        self.assertAlmostEqual(ms, 1.0)


class LabelTest(unittest.TestCase):

    RESPONSE = ("Prioritize the Atlas data pipeline and document the "
                "benchmark results. Then unblock the Redis cluster "
                "migration by fixing the Terraform permissions error.")

    def _label(self, version):
        injected = [
            {"memory_id": "shared", "text": SHARED,
             "memory_type": "conversation"},
            {"memory_id": "unique", "text": UNIQUE,
             "memory_type": "task_context"},
        ]
        context = [{"memory_id": "dup", "text": DUP}]
        labels = _labeler(version).label_trial(
            injected, self.RESPONSE, context=context, query_text=QUERY)
        return {lb.memory_id: lb for lb in labels}

    def test_v2_does_not_credit_content_another_memory_has(self):
        v2 = self._label(LABELER_VERSION_V2)
        self.assertFalse(v2["shared"].used)
        self.assertTrue(v2["unique"].used)
        self.assertGreater(v2["unique"].specific_lexical, 0.5)
        # v1 credits both: the shared memory's words are all there.
        v1 = self._label("v1")
        self.assertTrue(v1["shared"].used)
        self.assertIsNone(v1["shared"].margin)

    def test_config(self):
        lab = UsageLabeler.from_config({"usage_labeler": {
            "version": "v2",
            "v2": {"profile": {"margin": 0.2}}}})
        self.assertEqual(lab.version, "v2")
        self.assertEqual(lab.v2_thresholds["profile"]["margin"], 0.2)
        self.assertIn("specific_lexical", lab.v2_thresholds["profile"])
        with self.assertRaises(ValueError):
            UsageLabeler(version="v9")
        with self.assertRaises(ValueError):
            UsageLabeler(version="v2", v2_thresholds={"profile": {"x": 1}})
        # Missing version keeps v1 (old configs).
        self.assertEqual(UsageLabeler.from_config({}).version, "v1")


class RunnerTest(unittest.TestCase):

    def test_usage_event_carries_v2_features(self):
        d = tempfile.mkdtemp(prefix="usage_v2_")
        try:
            el = EpisodeLogger(directory=d)
            runner = UsageLabelerRunner(
                el, model_getter=MemoryManager._get_redundancy_model,
                version="v2")
            runner.label_async(
                injected=[{"memory_id": "unique", "text": UNIQUE,
                           "memory_type": "task_context"}],
                response_text=LabelTest.RESPONSE, run_id="r",
                trial_id="0", user_id="u", llm_core="q",
                context=[{"memory_id": "dup", "text": DUP}],
                query_text=QUERY)
            path = os.path.join(d, "r.jsonl")
            for _ in range(200):
                if os.path.exists(path) and open(path).read().strip():
                    break
                time.sleep(0.05)
            ev = json.loads(open(path).read().splitlines()[0])
            self.assertEqual(ev["labeler_version"], "v2")
            self.assertIn("v2_thresholds", ev)
            lab = ev["labels"][0]
            self.assertTrue(lab["used"])
            self.assertIn("margin", lab)
            self.assertIn("specific_lexical", lab)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class InjectorContextTest(unittest.TestCase):

    def test_context_texts_are_formatted_candidates(self):
        from aios.memory.context_injector import ContextInjector
        cands = [{"memory_id": "p", "content": json.dumps(
            {"user_name": "Ana", "preferred_language": "Go"}),
            "metadata": {"memory_type": "profile"}}]
        out = ContextInjector._context_texts(cands)
        self.assertEqual(out[0]["memory_id"], "p")
        self.assertEqual(out[0]["memory_type"], "profile")
        self.assertTrue(out[0]["text"].startswith("User profile:"))


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# pm_v1 regression (Subtask 15)
# ---------------------------------------------------------------------------
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..",
                                     ".."))
_PM_V1 = os.path.join(_ROOT, "tests", "fixtures", "usage_labels_pm_v1.jsonl")
# Balanced accuracy, labeled-used injected memories vs same-user hard
# negatives, at the shipped v2 thresholds (in sample), recorded in
# Subtask 15. The floor is the subtask's 0.75 target.
_RECORDED_V2 = {"conversation": 0.887, "profile": 0.919,
                "task_context": 0.991}
_TOLERANCE = 0.03
_FLOOR = 0.75


def _fixture():
    with open(_PM_V1) as fh:
        return [json.loads(l) for l in fh if l.strip()]


def _shipped_v2():
    import yaml
    with open(os.path.join(_ROOT, "aios", "config",
                           "config.yaml.example")) as fh:
        ul = yaml.safe_load(fh)["memory"]["usage_labeler"]
    return UsageLabeler(version=ul["version"], v2_thresholds=ul["v2"])


def _bal_acc(rows, mt, used):
    pos = [r for r in rows if r["memory_type"] == mt and r["y"]]
    hard = [r for r in rows if r["memory_type"] == mt and r["kind"] == "hard"]
    return (sum(map(used, pos)) / len(pos)
            + 1 - sum(map(used, hard)) / len(hard)) / 2


class PmV1RegressionTest(unittest.TestCase):

    def test_fixture_shape(self):
        rows = _fixture()
        kinds = {r["kind"] for r in rows}
        self.assertEqual(kinds, {"injected", "hard", "easy"})
        self.assertEqual(len({r["user_key"] for r in rows}), 4)
        self.assertEqual({r["model"] for r in rows},
                         {"qwen2.5:7b", "llama3.1:8b", "gpt-4o"})
        for mt in _RECORDED_V2:
            self.assertGreaterEqual(sum(1 for r in rows if r["y"] and
                                        r["memory_type"] == mt), 25)

    def test_shipped_v2_reaches_its_recorded_accuracy(self):
        rows = _fixture()
        lab = _shipped_v2()
        self.assertEqual(lab.version, "v2")
        for mt, recorded in _RECORDED_V2.items():
            thr = lab.v2_thresholds[mt]
            ba = _bal_acc(rows, mt, lambda r: (
                r["f"]["margin_sentence"] >= thr["margin"]
                or r["f"]["spec_lex"] >= thr["specific_lexical"]))
            self.assertGreaterEqual(ba, recorded - _TOLERANCE, mt)
            self.assertGreaterEqual(ba, _FLOOR, mt)

    def test_old_labeler_and_always_used_fail_on_hard_negatives(self):
        rows = _fixture()
        for mt in _RECORDED_V2:
            old = _bal_acc(rows, mt, lambda r: (
                r["f"]["sem_v1"] >= 0.70 or r["f"]["lex_v1"] >= 0.35))
            self.assertLess(old, _FLOOR, mt)
            self.assertAlmostEqual(_bal_acc(rows, mt, lambda r: True), 0.5)

    def test_held_out_users(self):
        # Leave-one-user-out: thresholds fit on three users, scored on
        # the fourth, pooled. Must clear the floor for every type.
        import sys
        sys.path.insert(0, os.path.join(_ROOT, "scripts"))
        import usage_validation as uv
        rows = _fixture()
        users = sorted({r["user_key"] for r in rows})
        for mt in _RECORDED_V2:
            lp = uv.loo_pooled("v2", rows, users, mt)
            self.assertGreaterEqual(lp["bal_acc_hard"], _FLOOR, mt)

    def test_features_do_not_drift(self):
        import sys
        sys.path.insert(0, os.path.join(_ROOT, "scripts"))
        import usage_validation as uv
        full = [dict(r) for r in _fixture() if "response" in r]
        self.assertEqual(len(full), 15)
        stored = [dict(r["f"]) for r in full]
        uv.add_features(full)
        for want, row in zip(stored, full):
            for k in ("margin_sentence", "spec_lex", "sem_v1", "lex_v1"):
                self.assertAlmostEqual(row["f"][k], want[k], places=3,
                                       msg=k)

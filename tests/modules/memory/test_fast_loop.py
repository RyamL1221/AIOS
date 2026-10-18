"""Tests for the Subtask-14 fast loop: schema v3, update rules, the
subscriber, replay, finalize and config validation.

The simulation tests (recovery of planted truth) are in
``test_fast_loop_sim.py``.
"""
import json
import os
import shutil
import sqlite3
import tempfile
import threading
import unittest

from aios.memory.learner.episodes import EpisodeLogger
from aios.memory.learner.fast_loop import (
    DEFAULT_LABELER_NOISE,
    DEFAULT_MISS_WEIGHTS,
    FastLoopConfig,
    FastLoopConfigError,
    FastLoopSubscriber,
    apply_trial,
    event_key,
    finalize_run,
    read_episode_log,
    register_fast_loop,
    replay_events,
)
from aios.memory.learner.store import (
    FL_MICRO,
    SCHEMA_VERSION,
    LearnerStore,
)

_HERE = os.path.dirname(os.path.abspath(__file__))
_FIX = os.path.join(_HERE, "_fixtures")
CORE = "qwen2.5:7b"
RUN = "run1"
USER = "alice__kernel_shared"


def _ev(event, trial, **fields):
    rec = {"event": event, "ts": 1.0, "run_id": RUN,
           "trial_id": str(trial), "user_id": USER, "llm_core": CORE}
    rec.update(fields)
    return rec


def _write(trial, mid, mt="profile", decision="admit", max_sim=None,
           ft=None, shadow_id=None, tier="active"):
    return _ev("write", trial, memory_type=mt, gate="novelty",
               threshold=0.9, max_sim=max_sim, decision=decision,
               memory_id=mid if decision != "reject" else None,
               content_tokens=10, extraction_tokens=None,
               memory_text=f"text {mid}", fact_type=ft or f"{mt}:new",
               fields_changed=[], nearest_memory_id=None,
               shadow_id=shadow_id,
               tier=tier if decision == "admit" else None)


def _retrieval(trial, cands, kept):
    return _ev("retrieval", trial, query_tokens=5,
               candidates=[{"id": i, "score": s, "raw_cosine": None,
                            "text": f"text {i}"} for i, s in cands],
               kept_ids=list(kept), threshold=None)


def _injection(trial, ids, drops=None):
    return _ev("injection", trial,
               injected=[{"id": i, "text": "two words"} for i in ids],
               redundancy_drops=drops, redundancy_pairwise=None,
               memory_block_text="b", memory_block_tokens=7 * len(ids))


def _usage(trial, labels):
    return _ev("usage", trial,
               labels=[{"memory_id": m, "semantic": 0, "lexical": 0,
                        "used": u} for m, u in labels],
               semantic_threshold=0.7, lexical_threshold=0.35,
               labeler_version="v1")


def _reward(trial, missing=()):
    return _ev("reward", trial, reward_value=4.0,
               judge_scores={"profile_usage_score": 4},
               missing_facts=[{"fact_id": f, "text": f, "category": c,
                               "value": f} for f, c, _, _ in missing])


def _misses(trial, missing):
    return [_ev("miss", trial, fact_id=f, fact_text=f, fact_category=c,
                attribution=a, matched_memory_id=m, match_score=0.9,
                match_rule="value", fact_value=f)
            for f, c, a, m in missing]


def _snap(store):
    return json.dumps(store.fast_loop_snapshot(), sort_keys=True)


def _bin(store, gate, mt, b):
    for row in store.list_gate_bins(gate=gate):
        if row["memory_type"] == mt and row["bin"] == b:
            return row
    return None


# ---------------------------------------------------------------------------
class MigrationV2toV3Test(unittest.TestCase):
    """Schema v3 migrates real v2 sidecars in place (Subtask 13 runs)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fl_migrate_")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def _copy(self, name):
        path = os.path.join(self.dir, name)
        shutil.copy(os.path.join(_FIX, name), path)
        return path

    def _raw(self, path, sql):
        conn = sqlite3.connect(path)
        try:
            return conn.execute(sql).fetchall()
        finally:
            conn.close()

    def test_fixtures_are_really_v2(self):
        for name in ("learner_store_v2_probation.sqlite",
                     "learner_store_v2_shadow.sqlite"):
            path = os.path.join(_FIX, name)
            self.assertEqual(self._raw(path, "SELECT version FROM "
                                       "schema_version"), [(2,)])
            cols = [r[1] for r in self._raw(
                path, "PRAGMA table_info(memory_stats)")]
            self.assertIn("tier", cols)
            self.assertNotIn("fl_used", cols)

    def test_probation_sidecar_upgraded_keeping_rows(self):
        path = self._copy("learner_store_v2_probation.sqlite")
        before = self._raw(
            path, "SELECT memory_id, tier, user_id, idle_trials, "
                  "probation_payload, injected FROM memory_stats "
                  "ORDER BY memory_id")
        self.assertEqual(len(before), 3)
        store = LearnerStore(path)
        try:
            # v2 -> v3 -> v4 (current, Subtask 16).
            self.assertEqual(SCHEMA_VERSION, 4)
            self.assertEqual(self._raw(path, "SELECT version FROM "
                                       "schema_version"), [(4,)])
            after = self._raw(
                path, "SELECT memory_id, tier, user_id, idle_trials, "
                      "probation_payload, injected FROM memory_stats "
                      "ORDER BY memory_id")
            self.assertEqual(before, after)
            probation = store.list_probation()
            self.assertEqual(len(probation), 3)
            row = store.get_fl_memory(probation[0].memory_id)
            self.assertEqual((row["fl_used"], row["fl_misses"],
                              row["fl_discounted"]), (0, {}, {}))
            # The new tables exist and the fast loop works on the file.
            apply_trial(store, None, [_write(0, "m1"), _reward(0)])
            self.assertEqual(len(store.list_trial_stats()), 1)
        finally:
            store.close()
        # Reopening a v3 file is a no-op.
        LearnerStore(path).close()

    def test_shadow_sidecar_upgraded_keeping_rows(self):
        path = self._copy("learner_store_v2_shadow.sqlite")
        before = self._raw(path, "SELECT * FROM shadow_memories "
                                 "ORDER BY shadow_id")
        self.assertEqual(len(before), 10)
        store = LearnerStore(path)
        try:
            after = self._raw(path, "SELECT * FROM shadow_memories "
                                    "ORDER BY shadow_id")
            self.assertEqual(before, after)
            fcols = [r[1] for r in self._raw(
                path, "PRAGMA table_info(fact_type_stats)")]
            for col in ("memory_type", "admits", "labeled_used",
                        "discounted"):
                self.assertIn(col, fcols)
            tables = {r[0] for r in self._raw(
                path, "SELECT name FROM sqlite_master WHERE type='table'")}
            for t in ("gate_bins", "trial_stats", "fl_applied",
                      "fl_clocks", "fl_history", "fl_base", "fl_refs"):
                self.assertIn(t, tables)
        finally:
            store.close()


# ---------------------------------------------------------------------------
class ConfigTest(unittest.TestCase):

    def test_defaults(self):
        cfg = FastLoopConfig.from_config({})
        self.assertFalse(cfg.enabled)
        self.assertEqual((cfg.discount_gamma, cfg.bin_width), (0.98, 0.02))
        self.assertEqual(cfg.miss_weights, DEFAULT_MISS_WEIGHTS)
        self.assertEqual(cfg.labeler_noise, DEFAULT_LABELER_NOISE)
        self.assertEqual(cfg.miss_weight("profile_style"), 0.0)
        self.assertEqual(cfg.miss_weight("something_new"), 0.475)
        self.assertEqual(cfg.noise("task_context"), (0.024, 0.018))
        self.assertEqual(cfg.noise("unknown"), (0.05, 0.096))

    def test_bins(self):
        cfg = FastLoopConfig()
        self.assertEqual(cfg.bin(0.0), 0)
        self.assertEqual(cfg.bin(0.58), 29)   # not 28 (float floor)
        self.assertEqual(cfg.bin(0.55), 27)
        self.assertEqual(cfg.bin(1.0), 50)
        self.assertEqual(cfg.bin(1.5), 50)
        self.assertEqual(cfg.bin(-0.2), 0)

    def test_overrides(self):
        cfg = FastLoopConfig.from_config({"gate_learner": {
            "fast_loop": {"enabled": True, "discount_gamma": 0.9,
                          "bin_width": 0.05},
            "miss_weights": {"profile_tool": 0.5},
            "labeler_noise": {"profile": {"fpr": 0.1}},
        }})
        self.assertTrue(cfg.enabled)
        self.assertEqual(cfg.miss_weight("profile_tool"), 0.5)
        self.assertEqual(cfg.noise("profile"), (0.1, 0.138))

    def test_invalid_values_fail_naming_the_key(self):
        bad = [
            ({"fast_loop": {"enabled": "yes"}}, "enabled"),
            ({"fast_loop": {"discount_gamma": 0}}, "discount_gamma"),
            ({"fast_loop": {"discount_gamma": 1.5}}, "discount_gamma"),
            ({"fast_loop": {"bin_width": -1}}, "bin_width"),
            ({"fast_loop": {"gamma": 0.9}}, "unknown key"),
            ({"miss_weights": {"profile_tool": 2}}, "profile_tool"),
            ({"labeler_noise": {"profile": {"fpr": 0.6, "fnr": 0.5}}},
             "fpr + fnr"),
            ({"labeler_noise": {"profile": {"tpr": 0.6}}}, "profile"),
        ]
        for block, needle in bad:
            with self.subTest(block=block):
                with self.assertRaises(FastLoopConfigError) as cm:
                    FastLoopConfig.from_config({"gate_learner": block})
                self.assertIn(needle, str(cm.exception))

    def test_config_files_validate(self):
        import yaml
        root = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
        for name in ("config.yaml.example",):
            with open(os.path.join(root, "aios", "config", name)) as fh:
                mem = yaml.safe_load(fh)["memory"]
            cfg = FastLoopConfig.from_config(mem)
            self.assertFalse(cfg.enabled)
            self.assertEqual(cfg.miss_weights, DEFAULT_MISS_WEIGHTS)
            self.assertEqual(cfg.labeler_noise, DEFAULT_LABELER_NOISE)


# ---------------------------------------------------------------------------
class UpdateRuleTest(unittest.TestCase):

    def setUp(self):
        self.store = LearnerStore(":memory:")
        self.cfg = FastLoopConfig()

    def apply(self, events, prior=()):
        return apply_trial(self.store, None, events, prior, self.cfg)

    def test_needs_reward_for_first_application(self):
        self.assertFalse(self.apply([_write(0, "p1")]))
        self.assertEqual(self.store.list_trial_stats(), [])

    def test_trial_zero_writes_and_retrieval_bins(self):
        self.apply([
            _write(0, "p1", "profile", max_sim=0.0),
            _write(0, "t1", "task_context", max_sim=0.3),
            _retrieval(0, [("p1", 0.60), ("t1", 0.40)], kept=["p1"]),
            _injection(0, ["p1"]),
            _ev("response", 0, response_text="x", model=CORE,
                provider_prompt_tokens=1, provider_completion_tokens=1),
            _usage(0, [("p1", True)]),
            _reward(0),
        ])
        trial = self.store.get_trial_stats(RUN, "0")
        self.assertEqual((trial["user_clock"], trial["core_clock"],
                          trial["injected_count"], trial["used_count"],
                          trial["block_tokens"], trial["reward"]),
                         (1, 1, 1, 1, 7, 4.0))
        p1 = self.store.get_fl_memory("p1")
        self.assertEqual((p1["fl_retrievals"], p1["fl_kept"],
                          p1["fl_injected"], p1["fl_used"],
                          p1["last_injected_trial"], p1["last_used_trial"],
                          p1["memory_type"], p1["fl_admit_bin"]),
                         (1, 1, 1, 1, 1, 1, "profile", 0))
        self.assertEqual(p1["fl_injected_tokens"], 2)
        t1 = self.store.get_fl_memory("t1")
        self.assertEqual((t1["fl_retrievals"], t1["fl_kept"]), (1, 0))
        self.assertEqual(_bin(self.store, "retrieval", "profile",
                              30)["kept_used"], 1)
        self.assertEqual(_bin(self.store, "retrieval", "task_context",
                              20)["dropped"], 1)
        self.assertEqual(_bin(self.store, "novelty", "task_context",
                              15)["admitted"], 1)
        facts = {r["fact_type"]: r for r in
                 self.store.list_fact_type_stats()}
        self.assertEqual((facts["profile:new"]["admits"],
                          facts["profile:new"]["injected"],
                          facts["profile:new"]["labeled_used"],
                          facts["profile:new"]["memory_type"]),
                         (1, 1, 1, "profile"))

    def test_kept_not_injected_and_write_decisions(self):
        self.apply([
            _write(0, "a", "conversation", max_sim=0.2, ft="conversation"),
            _write(0, None, "conversation", decision="reject",
                   max_sim=0.95, ft="conversation", shadow_id="s1"),
            _write(0, "t", "task_context", decision="update",
                   ft="task_context:multi"),
            _write(0, "p", "profile", decision="noop",
                   ft="profile:unchanged"),
            _retrieval(0, [("a", 0.7), ("b", 0.6)], kept=["a", "b"]),
            _injection(0, ["a"]),
            _reward(0),
        ])
        self.assertEqual(_bin(self.store, "retrieval", "",
                              30)["kept_not_injected"], 1)
        self.assertEqual(_bin(self.store, "novelty", "conversation",
                              47)["rejected"], 1)
        facts = {r["fact_type"]: r for r in
                 self.store.list_fact_type_stats()}
        self.assertEqual(facts["conversation"]["rejects"], 1)
        self.assertEqual(facts["conversation"]["admits"], 1)
        self.assertEqual(facts["task_context:multi"]["updates"], 1)
        self.assertEqual(facts["profile:unchanged"]["noops"], 1)

    def test_misses_feed_bins_with_weights(self):
        missing = [
            ("f1", "profile_tool", "retrieval_gate", "d1"),
            ("f2", "profile_style", "retrieval_gate", "d1"),
            ("f3", "task_blocker", "write_gate", "shadow:s9"),
            ("f4", "task_project", "injection_gate", "r1"),
            ("f5", "task_project", "never_written", None),
        ]
        self.apply([
            _write(0, None, "conversation", decision="reject",
                   max_sim=0.95, ft="conversation", shadow_id="s9"),
            _write(0, "d1", "profile", max_sim=0.0),
            _write(0, "r1", "task_context", max_sim=0.0),
            _retrieval(0, [("d1", 0.40), ("r1", 0.7), ("k1", 0.8)],
                       kept=["r1", "k1"]),
            _injection(0, ["k1"], drops=[{"dropped_id": "r1",
                                          "kept_id": "k1",
                                          "similarity": 0.91}]),
            _reward(0, missing),
            *_misses(0, missing),
        ])
        b = _bin(self.store, "retrieval", "profile", 20)
        self.assertEqual(b["dropped"], 1)
        # Two misses on one drop count once, at the larger weight
        # (profile_tool 0.625; profile_style 0.0).
        self.assertEqual(b["dropped_then_missed"], 1)
        self.assertEqual(b["dropped_then_missed_w"],
                         round(0.625 * FL_MICRO))
        red = _bin(self.store, "redundancy", "task_context", 45)
        self.assertEqual((red["dropped"], red["dropped_then_missed"]),
                         (1, 1))
        nov = _bin(self.store, "novelty", "conversation", 47)
        self.assertEqual((nov["rejected"], nov["rejected_then_missed"],
                          nov["rejected_then_missed_w"]),
                         (1, 1, round(0.373 * FL_MICRO)))
        facts = {r["fact_type"]: r for r in
                 self.store.list_fact_type_stats()}
        self.assertEqual(facts["conversation"]["write_gate_misses"], 1)
        d1 = self.store.get_fl_memory("d1")
        self.assertEqual(d1["fl_misses"], {"retrieval_gate": 2})
        self.assertEqual(d1["fl_misses_w"],
                         {"retrieval_gate": round(0.625 * FL_MICRO)})
        trial = self.store.get_trial_stats(RUN, "0")
        self.assertEqual(trial["missing_expected"], 5)
        self.assertEqual(trial["misses"]["attr:retrieval_gate"], 2)
        self.assertEqual(trial["misses"]["fact:profile_style"], 1)
        self.assertEqual(trial["misses_w"]["fact:profile_style"], 0)

    def test_a_reject_missed_in_several_trials_counts_once(self):
        self.apply([_write(0, None, "conversation", decision="reject",
                           max_sim=0.95, ft="conversation",
                           shadow_id="s1"), _reward(0)])
        for t, cat in ((1, "task_next_step"), (2, "profile_name")):
            missing = [(f"f{t}", cat, "write_gate", "shadow:s1")]
            self.apply([_reward(t, missing), *_misses(t, missing)])
        nov = _bin(self.store, "novelty", "conversation", 47)
        self.assertEqual((nov["rejected"], nov["rejected_then_missed"]),
                         (1, 1))
        self.assertEqual(nov["rejected_then_missed_w"],
                         round(0.888 * FL_MICRO))
        # Credited at the reject's own clock (trial 0 -> core clock 1).
        self.assertEqual(nov["d_clock"], 1)
        facts = {r["fact_type"]: r for r in
                 self.store.list_fact_type_stats()}
        self.assertEqual(facts["conversation"]["write_gate_misses"], 2)

    def test_redundancy_drop_is_not_a_similarity_drop(self):
        # As logged: kept_ids exclude the redundancy drop r1.
        missing = [("f1", "task_project", "retrieval_gate", "r1")]
        self.apply([
            _write(0, "k1", "task_context", max_sim=0.0),
            _write(0, "r1", "task_context", max_sim=0.0),
            _retrieval(0, [("k1", 0.8), ("r1", 0.7)], kept=["k1"]),
            _injection(0, ["k1"], drops=[{"dropped_id": "r1",
                                          "kept_id": "k1",
                                          "similarity": 0.91}]),
            _reward(0, missing),
            *_misses(0, missing),
        ])
        b = _bin(self.store, "retrieval", "task_context", 35)
        self.assertEqual((b["dropped"], b["kept_not_injected"],
                          b["dropped_then_missed"]), (0, 1, 0))
        red = _bin(self.store, "redundancy", "task_context", 45)
        # An old-log retrieval_gate label on a redundancy drop counts in
        # the redundancy bin.
        self.assertEqual((red["dropped"], red["dropped_then_missed"]),
                         (1, 1))
        hist = [h for h in self.store.fast_loop_snapshot()["history"]
                if h["counter"] == "dropped" and h["tbl"] == "bin"
                and '"retrieval"' in h["row_key"]]
        self.assertEqual(hist, [])

    def test_duplicates_do_not_double_count(self):
        events = [_write(0, "p", max_sim=0.1),
                  _retrieval(0, [("p", 0.7)], ["p"]),
                  _injection(0, ["p"]), _usage(0, [("p", True)]),
                  _reward(0)]
        self.apply(events + events)
        once = _snap(self.store)
        self.assertFalse(self.apply(events))
        self.assertEqual(_snap(self.store), once)
        self.assertEqual(self.store.get_fl_memory("p")["fl_used"], 1)

    def test_late_usage_is_applied_incrementally(self):
        self.apply([_write(0, "p", max_sim=0.1),
                    _retrieval(0, [("p", 0.7)], ["p"]),
                    _injection(0, ["p"]), _reward(0)])
        self.assertIsNone(_bin(self.store, "retrieval", "profile", 35))
        self.assertTrue(self.apply([_usage(0, [("p", True)])]))
        self.assertEqual(_bin(self.store, "retrieval", "profile",
                              35)["kept_used"], 1)
        self.assertEqual(self.store.get_trial_stats(RUN, "0")[
            "used_count"], 1)

    def test_later_use_credits_the_admit_bin_once_at_the_first_use(self):
        self.apply([_write(0, "c", "conversation", max_sim=0.62,
                           ft="conversation"), _reward(0)])
        for t in (1, 2, 3):
            self.apply([_retrieval(t, [("c", 0.6)], ["c"]),
                        _injection(t, ["c"]), _reward(t)])
        # Uses arrive out of order: trial 3 first, then trial 2.
        self.apply([_usage(3, [("c", True)])])
        self.apply([_usage(2, [("c", True)])])
        b = _bin(self.store, "novelty", "conversation", 31)
        self.assertEqual((b["admitted"], b["admitted_later_used"]), (1, 1))
        # Credit sits at trial 2's core clock (3), not trial 3's (4).
        self.assertEqual(self.store.get_fl_memory("c")[
            "fl_first_used_clock"], 3)

    def test_expiry_and_finalize_mark_never_used(self):
        self.apply([_write(0, "a", "conversation", max_sim=0.2,
                           ft="conversation", tier="probation"),
                    _write(0, "b", "conversation", max_sim=0.3,
                           ft="conversation"), _reward(0)])
        self.apply([_ev("tier", 1, memory_id="a", shadow_id="x",
                        action="expire", reason="max_trials"),
                    _reward(1)])
        self.assertEqual(_bin(self.store, "novelty", "conversation",
                              10)["admitted_never_used"], 1)
        facts = {r["fact_type"]: r for r in
                 self.store.list_fact_type_stats()}
        self.assertEqual((facts["conversation"]["probation_admits"],
                          facts["conversation"]["probation_expiries"]),
                         (1, 1))
        self.assertEqual(finalize_run(self.store, None, RUN), 1)
        self.assertEqual(finalize_run(self.store, None, RUN), 0)
        self.assertEqual(_bin(self.store, "novelty", "conversation",
                              15)["admitted_never_used"], 1)

    def test_discounted_counts(self):
        for t in range(3):
            self.apply([_retrieval(t, [("p", 0.7)], ["p"]),
                        _injection(t, ["p"]), _usage(t, [("p", True)]),
                        _reward(t)])
        row = self.store.get_fl_memory("p")
        g = 0.98
        self.assertAlmostEqual(row["fl_discounted"]["fl_used"],
                               1 + g + g * g, places=12)
        self.assertEqual(row["fl_used"], 3)
        self.assertEqual(row["fl_d_clock"], 3)

    def test_history_is_compacted_and_order_free(self):
        # 150 trials, then the same trials with usage arriving late.
        def trial(t):
            return [_retrieval(t, [("p", 0.7)], ["p"]),
                    _injection(t, ["p"]), _reward(t)]

        for t in range(150):
            self.apply(trial(t) + [_usage(t, [("p", t % 3 == 0)])])
        other = LearnerStore(":memory:")
        for t in range(150):
            apply_trial(other, None, trial(t), (), self.cfg)
            if t >= 2:
                apply_trial(other, None, [_usage(t - 2, [
                    ("p", (t - 2) % 3 == 0)])], (), self.cfg)
        for t in (148, 149):
            apply_trial(other, None, [_usage(t, [("p", t % 3 == 0)])], (),
                        self.cfg)
        self.assertEqual(_snap(self.store), _snap(other))
        hist = [h for h in self.store.fast_loop_snapshot()["history"]
                if h["tbl"] == "memory"]
        # Folded at multiples of the 64-clock window: at most two
        # windows of history are kept (latest 150 -> clocks 65..150).
        self.assertEqual(len({h["clock"] for h in hist}), 86)
        self.assertTrue(self.store.fast_loop_snapshot()["base"])


# ---------------------------------------------------------------------------
class SubscriberTest(unittest.TestCase):

    def _trial(self, t, missing=()):
        return ([_write(t, f"m{t}", max_sim=0.1),
                 _retrieval(t, [(f"m{t}", 0.7)], [f"m{t}"]),
                 _injection(t, [f"m{t}"]), _usage(t, [(f"m{t}", True)]),
                 _reward(t, missing)] + _misses(t, missing))

    def test_waits_for_all_misses(self):
        store = LearnerStore(":memory:")
        sub = FastLoopSubscriber(store, FastLoopConfig(),
                                 asynchronous=False)
        missing = [("f1", "profile_tool", "retrieval_gate", "x"),
                   ("f2", "profile_tool", "never_written", None)]
        events = self._trial(0, missing)
        for e in events[:-1]:
            sub.process(e)
        self.assertIsNone(store.get_trial_stats(RUN, "0"))
        sub.process(events[-1])
        self.assertIsNotNone(store.get_trial_stats(RUN, "0"))

    def test_misses_before_reward(self):
        # Online, the miss subscriber emits the misses inside the
        # reward's notify, before this subscriber sees the reward.
        store = LearnerStore(":memory:")
        sub = FastLoopSubscriber(store, FastLoopConfig(),
                                 asynchronous=False)
        missing = [("f1", "profile_tool", "retrieval_gate", "x")]
        events = self._trial(0, missing)
        reward, miss = events[-2], events[-1]
        for e in events[:-2] + [miss, reward]:
            sub.process(e)
        self.assertEqual(store.get_trial_stats(RUN, "0")["misses"],
                         {"attr:retrieval_gate": 1,
                          "fact:profile_tool": 1})

    def test_garbage_never_raises(self):
        store = LearnerStore(":memory:")
        sub = FastLoopSubscriber(store, FastLoopConfig(),
                                 asynchronous=False)
        for e in (None, 3, {}, {"event": "write"},
                  {"event": "retrieval", "trial_id": "0",
                   "candidates": "oops"},
                  {"event": "reward", "trial_id": "0", "missing_facts": 7}):
            sub.on_event(e)

    def test_worker_thread_matches_inline(self):
        events = [e for t in range(20) for e in self._trial(t)]
        a = LearnerStore(":memory:")
        replay_events(events, a)
        b = LearnerStore(":memory:")
        sub = FastLoopSubscriber(b, FastLoopConfig(), asynchronous=True)
        for e in events:
            sub.on_event(e)
        self.assertTrue(sub.flush(30))
        self.assertEqual(_snap(a), _snap(b))
        self.assertEqual(len(sub.latencies_ms), 20)
        self.assertNotEqual(threading.current_thread().name, "fast-loop")

    def test_online_through_episode_logger_equals_replay_of_its_log(self):
        tmp = tempfile.mkdtemp(prefix="fl_online_")
        try:
            el = EpisodeLogger(directory=tmp)
            store = LearnerStore(os.path.join(tmp, "online.sqlite"))

            class _MM:
                _fast_loop_config = FastLoopConfig(enabled=True)
                _write_tier_store = store

            mm = _MM()
            sub = register_fast_loop(mm, el, {})
            self.assertIs(mm._fast_loop, sub)
            for t in range(6):
                missing = [("f", "task_project", "retrieval_gate",
                            f"m{t}")] if t % 2 else []
                for e in self._trial(t, missing):
                    fields = {k: v for k, v in e.items()
                              if k not in ("event", "ts")}
                    el._emit(e["event"], fields)
            self.assertTrue(sub.flush(30))
            el.close()
            events = read_episode_log(os.path.join(tmp, f"{RUN}.jsonl"))
            offline = LearnerStore(":memory:")
            replay_events(events, offline)
            self.assertEqual(_snap(store), _snap(offline))
            self.assertEqual(len(store.list_trial_stats()), 6)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_disabled_registers_nothing(self):
        class _MM:
            _fast_loop_config = FastLoopConfig(enabled=False)

        el = EpisodeLogger(directory=tempfile.mkdtemp(), enabled=False)
        self.assertIsNone(register_fast_loop(_MM(), el, {}))
        self.assertEqual(el._subscribers, [])

    def test_event_key_is_stable_across_json_round_trip(self):
        e = _retrieval(0, [("a", 0.123456789)], ["a"])
        self.assertEqual(event_key(e), event_key(json.loads(json.dumps(e))))


if __name__ == "__main__":
    unittest.main()

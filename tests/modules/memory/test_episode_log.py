"""Tests for the run-scoped episode log + token accounting (Subtask 8).

Covers: each event type written with required fields; run_id + trial_id
propagation (including into the ConversationExtractor daemon thread);
the run-id fallback + one-time WARNING; concurrent writes produce valid
non-interleaved JSONL; a logging failure never breaks the caller;
fixed-tokenizer counts for a known string; and that store_count reflects
STORED memories (not post-gate retrieval).

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_episode_log.py
"""
from __future__ import annotations

import json
import logging
import os
import tempfile
import threading
import unittest

from aios.memory.learner.episodes import (
    EpisodeLogger,
    count_tokens,
    _KERNEL_RUN_ID,
)


def _read_jsonl(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


class TokenCountTest(unittest.TestCase):
    def test_fixed_tokenizer_known_string(self):
        # cl100k_base: "hello world" -> 2 tokens (stable, fixed encoder).
        self.assertEqual(count_tokens("hello world"), 2)
        self.assertEqual(count_tokens(""), 0)
        self.assertEqual(count_tokens(None), 0)
        # A longer known string is deterministic + positive.
        self.assertEqual(
            count_tokens("The user prefers Python."),
            count_tokens("The user prefers Python."),
        )
        self.assertGreater(count_tokens("The user prefers Python."), 0)


class EventFieldsTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp(prefix="episode_test_")
        self.el = EpisodeLogger(directory=self._dir, enabled=True)

    def tearDown(self):
        self.el.close()
        import shutil

        shutil.rmtree(self._dir, ignore_errors=True)

    def _path(self, run_id):
        return os.path.join(self._dir, f"{run_id}.jsonl")

    def test_all_six_event_types_with_required_fields(self):
        self.el.log_write(
            run_id="r", trial_id="t0", user_id="u", llm_core="qwen",
            memory_type="profile", gate="novelty", threshold=0.7,
            max_sim=0.1, decision="admit", memory_id="m1",
            content_tokens=5,
            extraction_tokens={"prompt_logical_tokens": 12},
        )
        self.el.log_retrieval(
            run_id="r", trial_id="t0", user_id="u", llm_core="qwen",
            query_tokens=3,
            candidates=[{"id": "m1", "score": 0.8, "raw_cosine": 0.8}],
            kept_ids=["m1"], threshold=0.5,
        )
        self.el.log_injection(
            run_id="r", trial_id="t0", user_id="u", llm_core="qwen",
            injected=[{"id": "m1", "text": "a fact"}],
            redundancy_drops=[{"dropped_id": "m2", "kept_id": "m1",
                               "similarity": 0.95}],
            memory_block_text="User: a fact",
            memory_block_tokens=count_tokens("User: a fact"),
        )
        self.el.log_response(
            run_id="r", trial_id="t0", user_id="u", llm_core="qwen",
            response_text="hi", model="qwen",
            provider_prompt_tokens=10, provider_completion_tokens=2,
        )
        self.el.log_reward(
            run_id="r", trial_id="t0", user_id="u", llm_core="qwen",
            reward_value=4.0,
            judge_scores={"profile": 1, "task": 2, "integration": 3},
            missing_facts=[],
        )
        self.el.log_store_count(
            run_id="r", trial_id="t0", user_id="u", llm_core="qwen",
            stored_count=3,
        )
        self.el.close()

        rows = _read_jsonl(self._path("r"))
        by_event = {r["event"]: r for r in rows}
        self.assertEqual(
            set(by_event),
            {"write", "retrieval", "injection", "response", "reward",
             "store_count"},
        )
        # Common envelope on every event.
        for r in rows:
            for key in ("run_id", "trial_id", "user_id", "llm_core",
                        "event", "ts"):
                self.assertIn(key, r)

        w = by_event["write"]
        for key in ("memory_type", "gate", "threshold", "max_sim",
                    "decision", "memory_id", "content_tokens",
                    "extraction_tokens"):
            self.assertIn(key, w)
        self.assertEqual(w["decision"], "admit")
        self.assertEqual(w["extraction_tokens"]["prompt_logical_tokens"], 12)

        rt = by_event["retrieval"]
        for key in ("query_tokens", "candidates", "kept_ids", "threshold"):
            self.assertIn(key, rt)
        self.assertEqual(rt["candidates"][0]["raw_cosine"], 0.8)

        inj = by_event["injection"]
        for key in ("injected", "redundancy_drops", "memory_block_text",
                    "memory_block_tokens"):
            self.assertIn(key, inj)
        self.assertEqual(inj["redundancy_drops"][0]["dropped_id"], "m2")

        resp = by_event["response"]
        for key in ("response_text", "model", "provider_prompt_tokens",
                    "provider_completion_tokens"):
            self.assertIn(key, resp)

        rew = by_event["reward"]
        for key in ("reward_value", "judge_scores", "missing_facts"):
            self.assertIn(key, rew)
        self.assertEqual(rew["judge_scores"]["integration"], 3)

        sc = by_event["store_count"]
        self.assertIn("stored_count", sc)
        self.assertEqual(sc["stored_count"], 3)

    def test_disabled_writes_nothing(self):
        el = EpisodeLogger(directory=self._dir, enabled=False)
        el.log_store_count(
            run_id="rx", trial_id="t", user_id="u", llm_core=None,
            stored_count=1,
        )
        el.close()
        self.assertFalse(os.path.exists(self._path("rx")))

    def test_subscriber_receives_events(self):
        seen = []
        self.el.subscribe(lambda rec: seen.append(rec["event"]))
        self.el.log_reward(
            run_id="r", trial_id="t", user_id="u", llm_core=None,
            reward_value=1.0,
        )
        self.assertEqual(seen, ["reward"])

    def _log_every_event_type(self, trial_id):
        common = dict(run_id="r", trial_id=trial_id, user_id="u",
                      llm_core="qwen")
        self.el.log_write(
            **common, memory_type="profile", gate="novelty", threshold=0.7,
            max_sim=0.1, decision="admit", memory_id="m1", content_tokens=5,
        )
        self.el.log_retrieval(
            **common, query_tokens=3, candidates=[], kept_ids=[],
            threshold=0.5,
        )
        self.el.log_injection(**common, injected=[])
        self.el.log_response(
            **common, response_text="hi", model="qwen",
            provider_prompt_tokens=1, provider_completion_tokens=1,
        )
        self.el.log_reward(**common, reward_value=1.0)
        self.el.log_store_count(**common, stored_count=1)
        self.el.log_miss(
            **common, fact_id="f", fact_text="t", fact_category="c",
            attribution="never_written",
        )
        self.el.log_usage(
            **common, labels=[], semantic_threshold=0.7,
            lexical_threshold=0.35, labeler_version="v",
        )

    def test_every_event_type_writes_string_trial_id(self):
        """trial_id is normalized to a string AT THE SOURCE (Subtask 11
        follow-up): the harness sends an int on reward/store_count while
        the request envelope sends a string, and every reader that joins
        events by trial used to patch that up itself. An int in must be a
        string in the file and in what subscribers see."""
        seen = []
        self.el.subscribe(seen.append)
        self._log_every_event_type(0)
        self.el.close()

        rows = _read_jsonl(self._path("r"))
        self.assertEqual(
            {r["event"] for r in rows},
            {"write", "retrieval", "injection", "response", "reward",
             "store_count", "miss", "usage"},
        )
        for r in rows + seen:
            self.assertIsInstance(r["trial_id"], str, r["event"])
            self.assertEqual(r["trial_id"], "0", r["event"])

    def test_none_trial_id_stays_none(self):
        self._log_every_event_type(None)
        self.el.close()
        for r in _read_jsonl(self._path("r")):
            self.assertIsNone(r["trial_id"], r["event"])


class RunIdFallbackTest(unittest.TestCase):
    def setUp(self):
        self._dir = tempfile.mkdtemp(prefix="episode_fallback_")

    def tearDown(self):
        import shutil

        shutil.rmtree(self._dir, ignore_errors=True)

    def test_fallback_and_one_time_warning(self):
        el = EpisodeLogger(directory=self._dir, enabled=True)
        with self.assertLogs("episode_log", level="WARNING") as cm:
            el.log_store_count(
                run_id=None, trial_id="t1", user_id="u", llm_core=None,
                stored_count=0,
            )
        # WARNING mentions the fallback run id.
        self.assertTrue(
            any(_KERNEL_RUN_ID in m for m in cm.output),
            cm.output,
        )
        # Second missing-run_id event must NOT emit another WARNING.
        import logging as _logging

        logger = _logging.getLogger("episode_log")
        # Capture via a handler to count warnings on the 2nd call.
        records = []

        class _H(_logging.Handler):
            def emit(self, r):
                records.append(r)

        h = _H()
        logger.addHandler(h)
        try:
            el.log_store_count(
                run_id=None, trial_id="t2", user_id="u", llm_core=None,
                stored_count=0,
            )
        finally:
            logger.removeHandler(h)
        self.assertEqual(
            [r for r in records if r.levelno >= _logging.WARNING], []
        )
        el.close()
        # Both events landed in the fallback file.
        fb = os.path.join(self._dir, f"{_KERNEL_RUN_ID}.jsonl")
        self.assertTrue(os.path.exists(fb))
        self.assertEqual(len(_read_jsonl(fb)), 2)


class ConcurrencyTest(unittest.TestCase):
    def test_concurrent_writes_valid_jsonl_no_interleave(self):
        d = tempfile.mkdtemp(prefix="episode_conc_")
        try:
            el = EpisodeLogger(directory=d, enabled=True)
            n_threads = 8
            per_thread = 200

            def worker(tno):
                for i in range(per_thread):
                    el.log_store_count(
                        run_id="r", trial_id=f"t{tno}_{i}",
                        user_id="u", llm_core="qwen", stored_count=i,
                    )

            threads = [
                threading.Thread(target=worker, args=(t,))
                for t in range(n_threads)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            el.close()

            path = os.path.join(d, "r.jsonl")
            # Every line must be valid JSON (no interleaving/corruption),
            # and the count must be exact.
            rows = _read_jsonl(path)
            self.assertEqual(len(rows), n_threads * per_thread)
            for r in rows:
                self.assertEqual(r["event"], "store_count")
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


class FailureIsolationTest(unittest.TestCase):
    def test_write_failure_does_not_raise(self):
        el = EpisodeLogger(directory="/nonexistent\0/bad", enabled=True)
        # A path that cannot be created (NUL byte) forces the write to
        # fail; the call must swallow it and return normally.
        try:
            el.log_reward(
                run_id="r", trial_id="t", user_id="u", llm_core=None,
                reward_value=1.0,
            )
        except Exception as e:  # pragma: no cover
            self.fail(f"episode write raised into caller: {e!r}")

    def test_subscriber_exception_isolated(self):
        d = tempfile.mkdtemp(prefix="episode_sub_")
        try:
            el = EpisodeLogger(directory=d, enabled=True)

            def bad(_rec):
                raise RuntimeError("subscriber boom")

            el.subscribe(bad)
            # Must not raise despite the bad subscriber.
            el.log_reward(
                run_id="r", trial_id="t", user_id="u", llm_core=None,
                reward_value=2.0,
            )
            el.close()
            # The event still landed in the file.
            self.assertEqual(
                len(_read_jsonl(os.path.join(d, "r.jsonl"))), 1
            )
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


class StoreCountNotPostGateTest(unittest.TestCase):
    """store_count must reflect STORED memories, counted via the
    provider's ungated ``count_user_memories`` — NOT post-gate
    retrieval. A gate that drops everything at retrieve time must still
    report the true stored count."""

    def test_store_count_uses_ungated_provider_count(self):
        from aios.memory.manager import MemoryManager
        from aios.memory.learner.episodes import EpisodeLogger

        d = tempfile.mkdtemp(prefix="episode_sc_")
        try:
            # Build a bare manager via __new__ and wire only what the
            # store_count path needs.
            m = MemoryManager.__new__(MemoryManager)
            m._episode_logger = EpisodeLogger(directory=d, enabled=True)

            class _Provider:
                def __init__(self):
                    self.ungated_calls = 0

                def count_user_memories(self, user_id):
                    # The ungated path reports the TRUE stored count.
                    self.ungated_calls += 1
                    return 7

                def retrieve_memory(self, query):
                    # A gate dropping everything would surface here; the
                    # store_count path must NOT call this.
                    raise AssertionError(
                        "store_count must not use gated retrieval"
                    )

            m.provider = _Provider()
            m._log_store_count_episode({
                "run_id": "r", "trial_id": "t", "user_id": "u",
                "llm_core": "qwen",
            })
            m._episode_logger.close()

            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["event"], "store_count")
            # Reports the ungated stored count (7), regardless of any
            # retrieval gate.
            self.assertEqual(rows[0]["stored_count"], 7)
            self.assertEqual(m.provider.ungated_calls, 1)
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


class ExtractorRunIdPropagationTest(unittest.TestCase):
    """run_id + trial_id propagate into the ConversationExtractor daemon
    thread and onto the write's metadata (which the write episode event
    and the gate read)."""

    def test_extractor_thread_carries_run_id_trial_id(self):
        from aios.memory.conversation_extractor import ConversationExtractor

        captured = {}
        done = threading.Event()

        class _MM:
            _mem0_native_mode = False

            def address_request(self, syscall):
                meta = syscall.query.params["metadata"]
                captured["run_id"] = meta.get("run_id")
                captured["trial_id"] = meta.get("trial_id")
                captured["llm_core"] = meta.get("llm_core")
                done.set()

                class _R:
                    success = True
                    memory_id = "m1"
                return _R()

        ext = ConversationExtractor.__new__(ConversationExtractor)
        ext.enabled = True
        ext.memory_manager = _MM()
        # Minimal attrs _store_conversation may read.
        ext._build_conversation_content = (
            lambda u, a: f"user: {u}\nassistant: {a}"
        )

        ext.extract_async(
            "assistant_agent", "hi", "hello",
            user_id="alex", trial_id="7", llm_core="qwen",
            run_id="RUN123",
        )
        self.assertTrue(done.wait(timeout=5), "extractor thread timed out")
        self.assertEqual(captured["run_id"], "RUN123")
        self.assertEqual(captured["trial_id"], "7")
        self.assertEqual(captured["llm_core"], "qwen")


class WriteEventMaxSimTest(unittest.TestCase):
    """The write event must carry the novelty probe's max_sim AND the
    resolved threshold under BOTH static and LinUCB policies (sourced
    from the decision, not the policy-private handle), and null under
    none/native (no probe runs)."""

    def _bare_manager(self, directory):
        from aios.memory.manager import MemoryManager
        from aios.memory.learner.episodes import EpisodeLogger

        m = MemoryManager.__new__(MemoryManager)
        m._episode_logger = EpisodeLogger(directory=directory, enabled=True)
        m._latest_llm_core = "qwen2.5:7b"
        m._llm_core_warned_users = set()
        return m

    def _note(self, content="a fact", mtype="profile"):
        class _Note:
            def __init__(self, c, mt):
                self.content = c
                self.metadata = {"memory_type": mt}
        return _Note(content, mtype)

    def _query(self, run_id="r", trial_id="t0", user_id="u"):
        from cerebrum.memory.apis import MemoryQuery
        return MemoryQuery(
            operation_type="add_memory",
            params={"content": "a fact", "metadata": {
                "run_id": run_id, "trial_id": trial_id,
                "user_id": user_id, "llm_core": "qwen2.5:7b",
            }},
        )

    def test_static_decision_carries_max_sim_and_threshold(self):
        from aios.memory.gating.static_policy import StaticPolicy
        from aios.memory.gating.types import GateContext, GATE_NOVELTY

        d = tempfile.mkdtemp(prefix="episode_write_static_")
        try:
            m = self._bare_manager(d)
            policy = StaticPolicy({
                "enabled": True,
                "novelty_threshold": {"default": 0.6, "overrides": []},
                "similarity_threshold": {"default": 0.5, "overrides": []},
                "redundancy_threshold": {"default": 0.7, "overrides": []},
            })
            ctx = GateContext(
                gate=GATE_NOVELTY, llm_core="qwen2.5:7b",
                task_type="profile", memory_type="profile",
                user_id="u", max_sim=0.42, has_type=True,
            )
            decision = policy.decide(ctx)
            # Mirror _novelty_gate_admits: stash the probe max_sim.
            decision._probe_max_sim = ctx.max_sim
            m._log_write_episode(
                query=self._query(), memory_note=self._note(),
                novelty_decision=decision, decision="admit",
                memory_id="m1", user_id="u",
            )
            m._episode_logger.close()
            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            w = rows[0]
            self.assertEqual(w["event"], "write")
            self.assertAlmostEqual(w["max_sim"], 0.42)
            self.assertAlmostEqual(w["threshold"], 0.6)  # static default
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)

    def test_linucb_decision_carries_max_sim_and_threshold(self):
        from aios.memory.gating.linucb_policy import LinUCBPolicy
        from aios.memory.gating.types import GateContext, GATE_NOVELTY

        d = tempfile.mkdtemp(prefix="episode_write_linucb_")
        try:
            m = self._bare_manager(d)
            policy = LinUCBPolicy({"enabled": True, "alpha": 1.0})
            ctx = GateContext(
                gate=GATE_NOVELTY, llm_core="qwen2.5:7b",
                task_type="profile", memory_type="profile",
                user_id="u", max_sim=0.31, has_type=True,
            )
            decision = policy.decide(ctx)
            decision._probe_max_sim = ctx.max_sim
            m._log_write_episode(
                query=self._query(), memory_note=self._note(),
                novelty_decision=decision, decision="admit",
                memory_id="m1", user_id="u",
            )
            m._episode_logger.close()
            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            w = rows[0]
            self.assertEqual(w["event"], "write")
            # max_sim is the probe value, regardless of policy.
            self.assertAlmostEqual(w["max_sim"], 0.31)
            # threshold is whatever arm the bandit selected — a real
            # float from the novelty action space (not None).
            self.assertIsNotNone(w["threshold"])
            self.assertIsInstance(w["threshold"], float)
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)

    def test_none_native_decision_is_null_max_sim_and_threshold(self):
        # none/native never run the novelty probe: address_request calls
        # _log_write_episode with novelty_decision=None. Both fields null.
        d = tempfile.mkdtemp(prefix="episode_write_none_")
        try:
            m = self._bare_manager(d)
            m._log_write_episode(
                query=self._query(), memory_note=self._note(),
                novelty_decision=None, decision="admit",
                memory_id="m1", user_id="u",
            )
            m._episode_logger.close()
            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            w = rows[0]
            self.assertIsNone(w["max_sim"])
            self.assertIsNone(w["threshold"])
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


class RedundancyDetailTest(unittest.TestCase):
    """_dedupe_by_redundancy_detailed returns drops (triggering pair) +
    full pairwise over survivors, without changing which memories are
    kept; the thin _dedupe_by_redundancy wrapper stays identical."""

    def _mgr(self):
        from aios.memory.manager import MemoryManager

        m = MemoryManager.__new__(MemoryManager)
        return m

    def _install_cosine(self, m, table):
        # Deterministic pairwise cosine keyed by unordered content pair.
        def _cos(a, b):
            return table.get(frozenset((a, b)), 0.0)
        m._pairwise_cosine = staticmethod(_cos)
        # Bind as instance attr so self._pairwise_cosine(...) works.
        m._pairwise_cosine = _cos

    def test_detailed_drops_and_pairwise(self):
        m = self._mgr()
        # a,b,c,d contents; c is a near-dup of a (cos 0.95 > 0.7).
        results = [
            {"memory_id": "a", "content": "alpha"},
            {"memory_id": "b", "content": "beta"},
            {"memory_id": "c", "content": "alpha2"},
            {"memory_id": "d", "content": "delta"},
        ]
        table = {
            frozenset(("alpha", "beta")): 0.10,
            frozenset(("alpha", "alpha2")): 0.95,   # triggers c drop vs a
            frozenset(("alpha", "delta")): 0.20,
            frozenset(("beta", "alpha2")): 0.30,
            frozenset(("beta", "delta")): 0.15,
            frozenset(("alpha2", "delta")): 0.25,
        }
        self._install_cosine(m, table)

        deduped, drops, pairwise = m._dedupe_by_redundancy_detailed(
            results, 0.7
        )
        kept_ids = [r["memory_id"] for r in deduped]
        # c dropped (near-dup of a); a, b, d kept — keep logic unchanged.
        self.assertEqual(kept_ids, ["a", "b", "d"])
        # The thin wrapper returns the SAME kept list.
        self.assertEqual(
            [r["memory_id"] for r in m._dedupe_by_redundancy(results, 0.7)],
            kept_ids,
        )
        # One drop, carrying the triggering pair + its cosine.
        self.assertEqual(len(drops), 1)
        self.assertEqual(drops[0]["dropped_id"], "c")
        self.assertEqual(drops[0]["kept_id"], "a")
        self.assertAlmostEqual(drops[0]["similarity"], 0.95)
        # Pairwise over the 3 survivors: C(3,2) = 3 pairs.
        self.assertEqual(len(pairwise), 3)
        pair_lookup = {
            frozenset((p["a_id"], p["b_id"])): p["similarity"]
            for p in pairwise
        }
        self.assertAlmostEqual(pair_lookup[frozenset(("a", "b"))], 0.10)
        self.assertAlmostEqual(pair_lookup[frozenset(("a", "d"))], 0.20)
        self.assertAlmostEqual(pair_lookup[frozenset(("b", "d"))], 0.15)

    def test_injection_event_records_drops_and_pairwise(self):
        from aios.memory.context_injector import ContextInjector
        from aios.memory.learner.episodes import EpisodeLogger

        d = tempfile.mkdtemp(prefix="episode_inj_detail_")
        try:
            ci = ContextInjector.__new__(ContextInjector)

            class _MM:
                _latest_llm_core = "qwen2.5:7b"

                def __init__(self, el):
                    self._episode_logger = el

            ci.memory_manager = _MM(
                EpisodeLogger(directory=d, enabled=True)
            )
            detail = {
                "redundancy_drops": [
                    {"dropped_id": "c", "kept_id": "a", "similarity": 0.95},
                ],
                "redundancy_pairwise": [
                    {"a_id": "a", "b_id": "b", "similarity": 0.1},
                ],
                "redundancy_threshold": 0.7,
            }
            ci._log_injection_episode(
                agent_name="assistant_agent", user_id="u",
                trial_id="t0", run_id="r",
                query=None,
                injected=[{"memory_id": "a", "content": "alpha"}],
                block_text="User: alpha",
                redundancy_detail=detail,
            )
            ci.memory_manager._episode_logger.close()
            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            ev = rows[0]
            self.assertEqual(ev["event"], "injection")
            self.assertEqual(ev["redundancy_drops"][0]["dropped_id"], "c")
            self.assertEqual(ev["redundancy_pairwise"][0]["a_id"], "a")
            self.assertGreater(ev["memory_block_tokens"], 0)
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)

    def test_injection_event_null_redundancy_when_gate_absent(self):
        # none/native: no redundancy gate ran -> record NULL, not [].
        from aios.memory.context_injector import ContextInjector
        from aios.memory.learner.episodes import EpisodeLogger

        d = tempfile.mkdtemp(prefix="episode_inj_null_")
        try:
            ci = ContextInjector.__new__(ContextInjector)

            class _MM:
                _latest_llm_core = None

                def __init__(self, el):
                    self._episode_logger = el

            ci.memory_manager = _MM(
                EpisodeLogger(directory=d, enabled=True)
            )
            ci._log_injection_episode(
                agent_name="assistant_agent", user_id="u",
                trial_id="t0", run_id="r",
                query=None,
                injected=[{"memory_id": "a", "content": "alpha"}],
                block_text="User: alpha",
                redundancy_detail=None,
            )
            ci.memory_manager._episode_logger.close()
            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            ev = rows[0]
            # Null (not []) distinguishes "not computed" from "no pairs".
            self.assertIsNone(ev["redundancy_drops"])
            self.assertIsNone(ev["redundancy_pairwise"])
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)

    def test_empty_injection_event_is_written(self):
        # Always-emit: an empty injection (injected=[], tokens=0) is still
        # written when the injector ran but nothing was injected.
        from aios.memory.context_injector import ContextInjector
        from aios.memory.learner.episodes import EpisodeLogger

        d = tempfile.mkdtemp(prefix="episode_inj_empty_")
        try:
            ci = ContextInjector.__new__(ContextInjector)

            class _MM:
                _latest_llm_core = "qwen2.5:7b"

                def __init__(self, el):
                    self._episode_logger = el

            ci.memory_manager = _MM(
                EpisodeLogger(directory=d, enabled=True)
            )
            ci._log_injection_episode(
                agent_name="assistant_agent", user_id="u",
                trial_id="t0", run_id="r",
                query=None,
                injected=[],
                block_text="",
                redundancy_detail={
                    "redundancy_drops": [], "redundancy_pairwise": [],
                },
            )
            ci.memory_manager._episode_logger.close()
            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            self.assertEqual(len(rows), 1)
            ev = rows[0]
            self.assertEqual(ev["event"], "injection")
            self.assertEqual(ev["injected"], [])
            self.assertEqual(ev["memory_block_tokens"], 0)
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


class AlwaysEmitInjectionIntegrationTest(unittest.TestCase):
    """Drive ContextInjector.inject() end-to-end with a stub manager
    where the retrieve gate DROPS ALL candidates, and assert an
    injection event with an empty list is still written."""

    def test_gate_drops_all_still_emits_injection_event(self):
        from aios.memory.context_injector import ContextInjector
        from aios.memory.learner.episodes import EpisodeLogger
        from cerebrum.llm.apis import LLMQuery
        from cerebrum.memory.apis import MemoryResponse

        d = tempfile.mkdtemp(prefix="episode_dropall_")
        try:
            el = EpisodeLogger(directory=d, enabled=True)

            class _Provider:
                def retrieve_memory(self, mem_query):
                    # Own retrieval returns two candidates scoped to the
                    # request user_id so they pass the user-partition
                    # filter if they survived the gate (they won't).
                    uid = (mem_query.params or {}).get("user_id")
                    return MemoryResponse(
                        success=True,
                        search_results=[
                            {"memory_id": "a", "content": "alpha",
                             "similarity": 0.8,
                             "metadata": {"user_id": uid,
                                          "owner_agent": "assistant_agent"}},
                            {"memory_id": "b", "content": "beta",
                             "similarity": 0.7,
                             "metadata": {"user_id": uid,
                                          "owner_agent": "assistant_agent"}},
                        ],
                    )

            class _MM:
                _latest_llm_core = "qwen2.5:7b"
                _mem0_native_mode = False
                _gate_trace_enabled = False
                barrier = None  # _await_pending_writes -> BYPASSED

                def __init__(self, provider, ep):
                    self.provider = provider
                    self._episode_logger = ep

                def _gates_active(self):
                    return True

                def _apply_retrieval_policy(
                    self, results, query, record_decisions=True,
                    decision_key_kind="syscall", detail_out=None,
                ):
                    # Gate DROPS ALL; still populate the redundancy detail
                    # (empty, since nothing survived) as the real gate does.
                    if detail_out is not None:
                        detail_out["redundancy_drops"] = []
                        detail_out["redundancy_pairwise"] = []
                        detail_out["redundancy_threshold"] = 0.9
                    return []

            ci = ContextInjector(
                memory_manager=_MM(_Provider(), el),
                config={"auto_inject": True, "relevance_threshold": 0.0,
                        "max_injected_memories": 5,
                        "max_memory_tokens": 1500},
            )
            q = LLMQuery(
                messages=[{"role": "user", "content": "hi"}],
                action_type="chat",
            )
            # user_id == agent_name so no cross-agent shared retrieval.
            ci.inject(
                "assistant_agent", q, user_id="assistant_agent",
                trial_id="t0", run_id="r",
            )
            el.close()

            rows = _read_jsonl(os.path.join(d, "r.jsonl"))
            inj = [e for e in rows if e["event"] == "injection"]
            self.assertEqual(
                len(inj), 1,
                "exactly one injection event expected when injector ran",
            )
            self.assertEqual(inj[0]["injected"], [])
            self.assertEqual(inj[0]["memory_block_tokens"], 0)
            # Retrieval event also present (injector ran retrieval).
            self.assertTrue(
                any(e["event"] == "retrieval" for e in rows)
            )
        finally:
            import shutil

            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main(verbosity=2)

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


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""Shared harness for the gate-policy golden-equivalence test
(Subtask 6).

Subtask 6 refactors the scattered gate logic (adaptive / static /
native branches + the LinUCB reward rules living inside manager.py) into
a pluggable ``GatePolicy`` interface. It is a PURE REFACTOR: behavior —
gate decisions, kept ids, bandit A/b state + update counts, and
``policy_trials.jsonl`` records (apart from ts/run_id) — must be
byte-identical in every mode.

This harness captures that behavior deterministically, the same way the
Subtask-2 injector golden did:

- A REAL ``MemoryManager`` built via ``__new__`` (no ConfigManager) with
  a stub provider that returns fixed ``similarity`` scores, so the
  novelty probe and similarity gate are deterministic.
- The redundancy gate's ``_pairwise_cosine`` (real MiniLM in prod) is
  stubbed to a deterministic content-equality cosine, so the golden is
  model-independent.
- The adaptive path uses the REAL ``PolicyManager`` (real LinUCB), but
  its exploration is deterministic: ``select_arm`` is ``argmax`` with
  lowest-index tie-break, and identical context vectors + identical
  reward sequences produce identical A/b matrices. We drive a FIXED
  script and seed the reject-subsample RNG, so the whole run is
  reproducible.

It drives a fixed script through each current mode:
  - ``both_off``  (frozen baseline: adaptive off, static off)
  - ``static_on`` (static thresholds)
  - ``adaptive_on`` (LinUCB; fixed reject-subsample seed)
  - ``native``    (mem0 native mode → all gates bypassed)

and records, per step: the gate decision + threshold + kept ids, plus —
after the whole script — the LinUCB A/b matrices and per-arm update
counts, and every ``policy_trials.jsonl`` record (ts/run_id normalized).

Both the golden generator and the equivalence test import this module,
so the ONLY thing that differs between capture and check is the code
under test.
"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import tempfile
from typing import Any, List, Optional


# ---------------------------------------------------------------------
# Log capture (Subtask 6 follow-up: golden also checks log output)
# ---------------------------------------------------------------------

# Volatile substrings scrubbed from log messages so the captured
# sequence is deterministic across runs (mem ids, hex run_ids, memory
# ids like "mem-3" are stable here, but real uuids / addresses are not).
_HEX32 = re.compile(r"\b[0-9a-f]{32}\b")
_UUID = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-"
    r"[0-9a-f]{4}-[0-9a-f]{12}\b"
)


_TMP_JSONL = re.compile(r"/[^\s]*\.jsonl")


def _scrub(msg: str) -> str:
    msg = _UUID.sub("<uuid>", msg)
    msg = _HEX32.sub("<hex>", msg)
    # NamedTemporaryFile trial_log path is volatile across runs.
    msg = _TMP_JSONL.sub("<trial_log>", msg)
    return msg


class _LogCapture(logging.Handler):
    """Collects (logger_name, levelname, rendered_message) per record."""

    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records: List[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = record.getMessage()
        except Exception:
            msg = str(record.msg)
        self.records.append({
            "logger": record.name,
            "level": record.levelname,
            "message": _scrub(msg),
        })


# ---------------------------------------------------------------------
# Deterministic stub provider
# ---------------------------------------------------------------------

class _GoldenProvider:
    """Provider stub with scripted retrieve results.

    ``add_memory`` returns a success response with a deterministic
    memory_id derived from a monotonic counter. ``retrieve_memory``
    returns a *scripted* result list keyed by the query content, so the
    novelty probe (add path) and the retrieve gate see fixed similarity
    scores. Never touches a real store or model.
    """

    mode = "kernel"  # overridden to "native" for the native mode

    def __init__(self):
        self._counter = 0
        # content -> list of result dicts to return from retrieve_memory
        self._scripted: dict = {}
        self._last_extraction_usage = None

    def script(self, content_key: str, results: List[dict]) -> None:
        self._scripted[content_key] = results

    def add_memory(self, memory_note):
        from cerebrum.memory.apis import MemoryResponse
        self._counter += 1
        mid = f"mem-{self._counter}"
        return MemoryResponse(success=True, memory_id=mid)

    def retrieve_memory(self, query):
        from cerebrum.memory.apis import MemoryResponse
        content = (query.params or {}).get("content", "")
        results = self._scripted.get(content, [])
        return MemoryResponse(
            success=True,
            search_results=copy.deepcopy(results),
        )

    def retrieve_memory_raw(self, query):
        from cerebrum.memory.apis import MemoryResponse
        return MemoryResponse(success=True, search_results=[])

    def sync_llm_from_query(self, llms):
        return None


class _NoBarrier:
    """Barrier stub: every op bypasses (sentinel seq)."""

    def acquire(self, user_id):
        return 0

    def release(self, user_id, seq, success):
        return None

    def snapshot(self, user_id):
        return 0

    def wait_until_drained(self, user_id, seq):
        from aios.memory.write_barrier import WaitOutcome
        return WaitOutcome.BYPASSED


def _result(mid, content, similarity=None, mtype="profile",
            owner="assistant_agent", user_id="alex", sharing="shared"):
    """Build a provider result dict (mirrors the real provider shape)."""
    return {
        "memory_id": mid,
        "id": mid,
        "content": content,
        "similarity": similarity,
        "score": None,
        "metadata": {
            "user_id": user_id,
            "owner_agent": owner,
            "memory_type": mtype,
            "sharing_policy": sharing,
        },
    }


# ---------------------------------------------------------------------
# Deterministic redundancy cosine (model-independent)
# ---------------------------------------------------------------------

def _deterministic_pairwise_cosine(a: str, b: str) -> float:
    """Content-equality cosine: 1.0 if identical text, else 0.0.

    Replaces the real MiniLM ``_pairwise_cosine`` (a @staticmethod, so
    this takes no ``self``) so the redundancy gate is deterministic and
    model-independent in the golden. Exact duplicates are dropped
    (cosine 1.0 > any threshold < 1.0); distinct content never is. This
    is exactly the regime the injector golden relied on.
    """
    return 1.0 if a == b else 0.0


# ---------------------------------------------------------------------
# Manager construction per mode
# ---------------------------------------------------------------------

# Static thresholds used for the static mode (scalars + one override to
# exercise the resolve_threshold override path).
def _static_cfg() -> dict:
    return {
        "enabled": True,
        "novelty_threshold": {
            "default": 0.70,
            "overrides": [
                {"llm_core": "qwen2.5:7b", "task_type": "profile",
                 "value": 0.60},
            ],
        },
        "similarity_threshold": 0.50,
        "redundancy_threshold": 0.90,
    }


def _make_manager(mode: str, trial_log_path: str):
    """Build a REAL MemoryManager via __new__ for the given mode.

    ``mode`` in {"both_off", "static_on", "adaptive_on", "native"}.
    """
    from aios.memory.manager import MemoryManager
    from aios.memory.gating import (
        NonePolicy, StaticPolicy, LinUCBPolicy,
    )

    m = MemoryManager.__new__(MemoryManager)
    m.log_mode = "console"
    provider = _GoldenProvider()
    m.provider = provider
    m.barrier = _NoBarrier()
    m._gate_trace_enabled = False
    m._mem0_native_mode = False
    m._latest_llm_core = "unknown"
    m._llm_core_warned_users = set()
    m._pending_reward_decisions = {}
    m._known_user_ids = __import__("collections").OrderedDict()

    if mode == "adaptive_on":
        # Deterministic reject subsampling: p=1.0 (every reject updates)
        # for the write script; the reject_subsample step overrides it
        # with p=0.5 + a fixed seed to exercise the sampled-out path.
        adaptive_cfg = {
            "enabled": True, "alpha": 1.0, "reject_reward": 2.0,
            "reject_reward_sample_rate": 1.0,
            "trial_log": trial_log_path,
        }
        policy = LinUCBPolicy(adaptive_cfg)
        m.gate_policy = policy
        m._gate_policy_mode = "linucb"
    elif mode == "static_on":
        policy = StaticPolicy(_static_cfg())
        m.gate_policy = policy
        m._gate_policy_mode = "static"
    elif mode == "native":
        m._mem0_native_mode = True
        provider.mode = "native"
        m.gate_policy = NonePolicy()
        m._gate_policy_mode = "none"
    else:  # both_off
        m.gate_policy = NonePolicy()
        m._gate_policy_mode = "none"

    return m


# ---------------------------------------------------------------------
# Syscall builders
# ---------------------------------------------------------------------

def _add_syscall(agent_name, content, memory_type, user_id="alex",
                 llm_core=None, trial_id=None):
    from aios.syscall.memory import MemorySyscall
    from cerebrum.memory.apis import MemoryQuery

    params = {
        "content": content,
        "metadata": {
            "user_id": user_id,
            "owner_agent": agent_name,
            "memory_type": memory_type,
            "sharing_policy": "shared",
        },
    }
    if llm_core is not None:
        params["llm_core"] = llm_core
    if trial_id is not None:
        params["trial_id"] = trial_id
    q = MemoryQuery(operation_type="add_memory", params=params)
    sc = MemorySyscall.__new__(MemorySyscall)
    sc.agent_name = agent_name
    sc.query = q
    sc.barrier_seq = 0
    sc.barrier_snapshot = 0
    return sc


def _retrieve_syscall(agent_name, content, user_id="alex",
                      llm_core=None, trial_id=None):
    from aios.syscall.memory import MemorySyscall
    from cerebrum.memory.apis import MemoryQuery

    params = {"content": content, "k": 5, "user_id": user_id}
    if llm_core is not None:
        params["llm_core"] = llm_core
    if trial_id is not None:
        params["trial_id"] = trial_id
    q = MemoryQuery(operation_type="retrieve_memory", params=params)
    sc = MemorySyscall.__new__(MemorySyscall)
    sc.agent_name = agent_name
    sc.query = q
    sc.barrier_seq = 0
    sc.barrier_snapshot = 0
    return sc


# ---------------------------------------------------------------------
# The fixed script
# ---------------------------------------------------------------------

def _ids(results) -> List[str]:
    out = []
    for r in results or []:
        if isinstance(r, dict):
            out.append(r.get("memory_id") or r.get("id"))
    return out


def run_mode(mode: str) -> dict:
    """Drive the fixed gate script through one mode; return a canonical
    dict of the observable behavior."""
    import numpy as np
    from aios.memory.manager import MemoryManager

    tmp = tempfile.NamedTemporaryFile(
        mode="w", suffix=".jsonl", delete=False
    )
    tmp.close()
    trial_log_path = tmp.name

    # Deterministic redundancy cosine for the whole run. NOTE:
    # ``_pairwise_cosine`` is a @staticmethod; capturing it off the
    # class UNWRAPS it to a plain function, so on restore we MUST
    # re-wrap with ``staticmethod(...)`` or a later real-manager call
    # would pass ``self`` as a 3rd positional arg and raise TypeError
    # (this corrupted subsequent tests in the suite before the fix).
    _orig_cosine = MemoryManager.__dict__["_pairwise_cosine"]
    MemoryManager._pairwise_cosine = staticmethod(
        _deterministic_pairwise_cosine
    )

    # Capture every log record emitted during the scripted run so the
    # golden also checks LOG OUTPUT equivalence (Subtask 6 follow-up).
    # Attach to the ``aios`` logger root so we catch aios.memory.manager,
    # aios.memory.gating.*, and aios.memory.providers.* alike. Records
    # are normalized (rendered message + level + logger name; volatile
    # ids scrubbed) so the sequence is deterministic and diffable.
    log_capture = _LogCapture()
    aios_logger = logging.getLogger("aios")
    _prev_level = aios_logger.level
    aios_logger.setLevel(logging.DEBUG)
    aios_logger.addHandler(log_capture)

    steps: List[dict] = []
    try:
        m = _make_manager(mode, trial_log_path)
        provider: _GoldenProvider = m.provider

        # --- WRITES: each memory_type, with and without llm_core ---
        # Script the novelty probe results per content so max_sim is
        # deterministic. Empty probe => max_sim 0.0 => admit (novel).
        write_script = [
            # (content, memory_type, llm_core, probe_results, label)
            ("profile fact one", "profile", "qwen2.5:7b", [],
             "profile_admit_first_of_type"),
            ("task fact one", "task_context", "qwen2.5:7b", [],
             "task_admit_first_of_type"),
            ("conv line one", "conversation", None, [],
             "conv_admit_no_llmcore"),
            # near-duplicate of an existing high-similarity memory:
            ("profile fact dup", "profile", "qwen2.5:7b",
             [_result("e1", "profile fact one", similarity=0.99,
                      mtype="profile")],
             "profile_high_sim"),
            # bootstrap fail-open case: high sim BUT no memory of a NEW
            # type yet => adaptive admits (forced); static rejects.
            ("newtype fact", "newtype", "qwen2.5:7b",
             [_result("e2", "unrelated", similarity=0.99,
                      mtype="profile")],
             "newtype_bootstrap"),
        ]
        for content, mtype, llm_core, probe, label in write_script:
            provider.script(content, probe)
            sc = _add_syscall("assistant_agent", content, mtype,
                              llm_core=llm_core, trial_id=None)
            resp = m.address_request(sc)
            steps.append({
                "step": "write",
                "label": label,
                "memory_type": mtype,
                "llm_core": llm_core or "<none>",
                "success": bool(getattr(resp, "success", False)),
                "memory_id": getattr(resp, "memory_id", None),
                "admitted": getattr(resp, "memory_id", None) is not None,
            })

        # --- INJECTOR-STYLE retrieval via _apply_retrieval_policy ---
        # (Direct call mirrors what ContextInjector does: injector key,
        # record_decisions=True.) Covers a normal set, a total wipeout,
        # and an empty retrieval.
        def _apply_injector(results, trial_id, label):
            from cerebrum.memory.apis import MemoryQuery
            q = MemoryQuery(
                operation_type="retrieve_memory",
                params={"content": "q", "k": 5, "user_id": "alex",
                        "llm_core": "qwen2.5:7b", "trial_id": trial_id},
            )
            # Mirror ContextInjector: run the reward-eligible injector
            # gate through the unified _apply_retrieval_policy when gates
            # are active, else keep everything (NonePolicy / native).
            if m._gates_active() and results:
                kept = m._apply_retrieval_policy(
                    results, q, record_decisions=True,
                    decision_key_kind="injector",
                )
            elif (
                m._gates_active()
                and getattr(m.gate_policy, "records_rewards", False)
            ):
                # empty-retrieval reward-record path (injector records a
                # decision even on zero candidates)
                kept = m._apply_retrieval_policy(
                    results, q, record_decisions=True,
                    decision_key_kind="injector",
                )
            else:
                kept = results
            steps.append({
                "step": "injector_retrieve",
                "label": label,
                "trial_id": trial_id,
                "input_ids": _ids(results),
                "kept_ids": _ids(kept),
            })

        normal_set = [
            _result("r1", "alpha content", similarity=0.80),
            _result("r2", "beta content", similarity=0.55),
            _result("r3", "alpha content", similarity=0.75),  # dup of r1
            _result("r4", "gamma content", similarity=0.10),  # low sim
        ]
        _apply_injector(copy.deepcopy(normal_set), "T1", "normal")

        wipeout_set = [
            _result("w1", "low1", similarity=0.05),
            _result("w2", "low2", similarity=0.02),
        ]
        _apply_injector(copy.deepcopy(wipeout_set), "T2", "wipeout")

        _apply_injector([], "T3", "empty")

        # --- SYSCALL retrieval via address_request (records nothing) ---
        provider.script("syscall query", [
            _result("s1", "syscall a", similarity=0.80),
            _result("s2", "syscall b", similarity=0.20),
        ])
        rsc = _retrieve_syscall(
            "assistant_agent", "syscall query",
            llm_core="qwen2.5:7b", trial_id="T4",
        )
        rresp = m.address_request(rsc)
        steps.append({
            "step": "syscall_retrieve",
            "label": "syscall",
            "kept_ids": _ids(getattr(rresp, "search_results", [])),
        })

        # --- REPORT_REWARD sequence ---
        # Reward T1 (injector kept memories) — equal split across the
        # similarity + redundancy decisions recorded for that trial.
        m.report_reward([], 4.0, {"trial_id": "T1"})
        steps.append({"step": "report_reward", "label": "reward_T1"})
        # Reward T2 (kept-wipeout counterfactual → similarity 0.0).
        m.report_reward([], 5.0, {"trial_id": "T2"})
        steps.append({"step": "report_reward", "label": "reward_T2"})
        # Reward T3 (empty retrieval still recorded an injector decision).
        m.report_reward([], 3.0, {"trial_id": "T3"})
        steps.append({"step": "report_reward", "label": "reward_T3"})

        # --- REJECT-REWARD SUBSAMPLING (fixed seed) ---
        # Drive a reject with subsampling p<1.0 and a fixed seed so the
        # sampled-in/out decision is reproducible. Only meaningful for
        # adaptive; harmless elsewhere.
        if mode == "adaptive_on":
            m.gate_policy._reject_reward_sample_rate = 0.5
            import random as _random
            m.gate_policy._reject_sample_rng = _random.Random(999)
            for i in range(4):
                content = f"reject sub {i}"
                provider.script(content, [
                    _result(f"x{i}", "unrelated", similarity=0.99,
                            mtype="profile"),
                ])
                sc = _add_syscall(
                    "assistant_agent", content, "profile",
                    llm_core="qwen2.5:7b",
                )
                resp = m.address_request(sc)
                steps.append({
                    "step": "reject_subsample",
                    "label": f"reject_{i}",
                    "admitted": getattr(resp, "memory_id", None)
                    is not None,
                })

        # --- Capture bandit state (adaptive only) ---
        bandit_state = None
        if mode == "adaptive_on":
            pol = m.gate_policy.policy
            bandit_state = {}
            for name in pol.bandit_names:
                bandit = pol._get_bandit(name)
                bandit_state[name] = {
                    "A": [a.round(6).tolist() for a in bandit._A],
                    "b": [b.round(6).tolist() for b in bandit._b],
                    "arm_update_counts": list(
                        bandit._arm_update_counts
                    ),
                }

        # --- Read policy_trials.jsonl records (normalize ts/run_id) ---
        trial_records = []
        with open(trial_log_path) as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                rec.pop("ts", None)
                rec["run_id"] = "<run_id>"
                # normalize context vectors to rounded lists
                if isinstance(rec.get("context"), list):
                    rec["context"] = [round(x, 6) for x in rec["context"]]
                trial_records.append(rec)

        return {
            "mode": mode,
            "steps": steps,
            "bandit_state": bandit_state,
            "trial_records": trial_records,
            "logs": list(log_capture.records),
        }
    finally:
        # ``_orig_cosine`` is the raw staticmethod object from __dict__,
        # so restore it directly (no re-wrap needed / no double-wrap).
        MemoryManager._pairwise_cosine = _orig_cosine
        aios_logger.removeHandler(log_capture)
        aios_logger.setLevel(_prev_level)
        try:
            os.unlink(trial_log_path)
        except OSError:
            pass


MODES = ("both_off", "static_on", "adaptive_on", "native")


def run_all() -> List[dict]:
    return [run_mode(mode) for mode in MODES]

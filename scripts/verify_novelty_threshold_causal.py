"""Subtask 11 verification — novelty (write) gate.

Mirrors Subtask 10's rigor for the WRITE side, plus two write-specific
sanity checks. In-process, real MemoryManager + real InHouseProvider
(embedding-based; no kernel server / Ollama), same rationale as
scripts/verify_retrieve_threshold_causal.py and policy_pilot.py.

Checks:
  1+2. Novelty threshold near-0.0 (admit iff max_sim < T, so ~reject
       everything) vs near-1.0 (admit ~everything) against the SAME
       conversationally-similar content, driven through the actual
       ConversationExtractor._store_conversation path (Subtask 8), with
       admit/reject counts read from KERNEL-LOG lines
       ("Recorded novelty decision" / "novelty gate REJECTED"). Uses the
       STATIC novelty gate for a deterministic threshold.
  3.   Conversation-typed ADAPTIVE bandit sanity: run several
       conversation-typed writes with the ADAPTIVE novelty gate on and
       confirm select_threshold produces VALID arm indices / no
       exceptions / no degenerate output. Scoped as "doesn't crash /
       valid output", NOT "the bandit learned".
  4.   Retrievability spot-check: an admitted write is confirmed
       findable via a direct provider.retrieve_memory call — not just
       via the write's success flag.

EVIDENCE: kernel-log lines, not any results file.

Run: .venv/bin/python scripts/verify_novelty_threshold_causal.py
"""
import logging
import os
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

_CAP: list[str] = []


class _Cap(logging.Handler):
    def emit(self, record):
        _CAP.append(record.getMessage())


def _install_capture():
    for name in ("aios.memory.manager", "aios.memory.conversation_extractor"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.DEBUG)  # DEBUG to catch "Recorded novelty decision"
        lg.addHandler(_Cap())


from aios.config.config_manager import config as global_config
from aios.memory.manager import MemoryManager
from aios.memory.policy import PolicyManager
from aios.memory.conversation_extractor import ConversationExtractor
from aios.syscall.memory import MemorySyscall
from cerebrum.memory.apis import MemoryQuery


# Conversationally-similar seed content (clusters in embedding space so
# novelty threshold choice visibly matters after the first write).
CONV = [
    ("What should I focus on for the weather API?",
     "Focus on rate limiting and caching for the weather API."),
    ("How do I improve the weather API?",
     "Add caching and better error handling to the weather API."),
    ("What's next for my weather API project?",
     "Consider deploying the weather API to AWS with autoscaling."),
    ("Any advice on the weather API?",
     "Add request throttling and monitoring to the weather API."),
    ("What should I prioritize on the weather service?",
     "Prioritize caching and rate limiting for the weather service."),
]


def _static_novelty_cfg(novelty_threshold: float) -> dict:
    return {
        "enabled": True,
        "novelty_threshold": {"default": novelty_threshold, "overrides": []},
        # retrieve gates irrelevant to the write path; keep permissive.
        "similarity_threshold": {"default": 0.0, "overrides": []},
        "redundancy_threshold": {"default": 0.999, "overrides": []},
    }


def _build_static(novelty_threshold: float) -> MemoryManager:
    mem = dict(global_config.config.get("memory", {}))
    mem["provider"] = "in-house"
    mem["adaptive_policy"] = {"enabled": False, "alpha": 1.0}
    mem["static_thresholds"] = _static_novelty_cfg(novelty_threshold)
    # Subtask 6: gating is now selected by gate_policy.mode; set it
    # explicitly to "static" so a base config.yaml carrying
    # gate_policy.mode=linucb does not override this script's intent.
    mem["gate_policy"] = {"mode": "static"}
    mem["auto_extract"] = True
    global_config.config["memory"] = mem
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto
    return MemoryManager(log_mode="console")


def _run_write_pass(novelty_threshold: float, user_id: str):
    _CAP.clear()
    mgr = _build_static(novelty_threshold)
    ext = ConversationExtractor(mgr, {"auto_extract": True})
    _CAP.clear()
    for u, a in CONV:
        # synchronous path (not the daemon thread) so we can read logs
        ext._store_conversation("assistant_agent", u, a, user_id=user_id)
    stored = sum(1 for m in _CAP
                 if m.startswith("Stored conversation memory"))
    gated = sum(1 for m in _CAP
                if "gated out by novelty gate" in m)
    # cross-check against the manager-side reject line too
    mgr_reject = sum(1 for m in _CAP
                     if "novelty gate REJECTED" in m
                     or "STATIC novelty gate REJECTED" in m)
    return {"threshold": novelty_threshold, "stored": stored,
            "gated": gated, "mgr_reject": mgr_reject, "mgr": mgr,
            "user_id": user_id}


def main():
    _install_capture()
    n = len(CONV)
    print(f"conversation writes per pass: {n}\n")

    # Pass HI-admit: near-1.0 => admit ~all
    B = _run_write_pass(0.999, f"st11_admit_{int(time.time())}")
    print(f"PASS admit (novelty_threshold=0.999, admit ~all): "
          f"stored={B['stored']} gated={B['gated']} "
          f"(mgr reject lines={B['mgr_reject']})")

    # Pass reject: near-0.0 => reject ~all (after the 1st, since
    # admit iff max_sim < threshold and similar content has max_sim>0)
    A = _run_write_pass(0.001, f"st11_reject_{int(time.time())}")
    print(f"PASS reject (novelty_threshold=0.001, reject ~all): "
          f"stored={A['stored']} gated={A['gated']} "
          f"(mgr reject lines={A['mgr_reject']})\n")

    ok = True
    if not (B["stored"] > A["stored"]):
        print(f"FAIL: expected admit-pass stored > reject-pass stored, "
              f"got {B['stored']} vs {A['stored']}")
        ok = False
    else:
        print(f"[1+2] OK: novelty threshold causally controls admission "
              f"— stored {B['stored']} (T=0.999) > {A['stored']} "
              f"(T=0.001); kernel-log sourced.")

    # ---- (4) Retrievability spot-check on an admitted write ----
    # Use the admit-pass manager; retrieve should find the stored convo.
    rq = MemoryQuery(operation_type="retrieve_memory",
                     params={"content": "weather API", "k": 10,
                             "user_id": B["user_id"],
                             "agent_name": "assistant_agent"})
    resp = B["mgr"].provider.retrieve_memory(rq)
    found = len(resp.search_results or [])
    if found > 0:
        print(f"[4] OK: retrievability spot-check — {found} admitted "
              f"conversational write(s) findable via direct "
              f"retrieve_memory (not just success flag).")
    else:
        print("[4] FAIL: admitted writes not retrievable")
        ok = False

    # ---- (3) conversation-typed ADAPTIVE bandit sanity ----
    print()
    _CAP.clear()
    mem = dict(global_config.config.get("memory", {}))
    mem["provider"] = "in-house"
    mem["adaptive_policy"] = {"enabled": True, "alpha": 1.0}
    mem.pop("static_thresholds", None)
    # Subtask 6: select the adaptive (LinUCB) policy explicitly.
    mem["gate_policy"] = {"mode": "linucb"}
    mem["auto_extract"] = True
    global_config.config["memory"] = mem
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto
    amgr = MemoryManager(log_mode="console")
    aext = ConversationExtractor(amgr, {"auto_extract": True})
    auser = f"st11_adaptive_{int(time.time())}"
    arm_seen = []
    # Subtask 6: the PolicyManager now lives on the LinUCB gate policy.
    orig_select = amgr.gate_policy.policy.select_threshold

    def _spy(bandit, llm_core, task_type):
        val, arm, ctx = orig_select(bandit, llm_core, task_type)
        if bandit == "novelty_threshold":
            arm_seen.append((task_type, arm, val))
        return val, arm, ctx

    amgr.gate_policy.policy.select_threshold = _spy
    crashed = None
    try:
        for u, a in CONV:
            aext._store_conversation("assistant_agent", u, a,
                                     user_id=auser)
    except Exception as e:  # pragma: no cover
        crashed = e

    n_arms = len(PolicyManager.ACTION_SPACES["novelty_threshold"])
    valid = all(
        tt == "conversation" and 0 <= arm < n_arms
        and isinstance(val, float)
        for tt, arm, val in arm_seen
    )
    if crashed:
        print(f"[3] FAIL: conversation-typed adaptive path crashed: "
              f"{crashed}")
        ok = False
    elif not arm_seen:
        print("[3] FAIL: no novelty select_threshold calls captured")
        ok = False
    elif not valid:
        print(f"[3] FAIL: degenerate arm output: {arm_seen}")
        ok = False
    else:
        print(f"[3] OK: {len(arm_seen)} conversation-typed novelty "
              f"decisions, all task_type='conversation', valid arm "
              f"indices in [0,{n_arms}), float thresholds, no crash.")
        print(f"     arms/vals: {arm_seen}")

    print("\n" + "=" * 60)
    if ok:
        print("ST11 PASS.")
        print("PROVES: novelty threshold causally controls write "
              "admission (kernel-log evidence); admitted writes are "
              "retrievable; conversation-typed adaptive decisions run "
              "without error with valid arms.")
        print("DOES NOT PROVE: that the bandit LEARNS anything "
              "meaningful about conversation-typed decisions — that "
              "needs far more data than a smoke test. Check (3) is "
              "'doesn't crash / valid output' ONLY. Also counts-based "
              "for admit/reject; no per-memory identity diff on the "
              "write side beyond the retrievability spot-check.")
    else:
        print("ST11 FAILED (see above).")
        sys.exit(1)


if __name__ == "__main__":
    main()

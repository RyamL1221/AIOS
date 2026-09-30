"""Subtask 10 verification — retrieve-threshold causally changes what
ContextInjector injects, proven from the KERNEL GATE-SITE LOG (not
results_*.json, which per Subtask 9 cannot reflect real injected content).

Approach (in-process, real MemoryManager + real InHouseProvider —
embedding-based gates need no chat LLM / Ollama / kernel server, same
rationale as scripts/policy_pilot.py):

  1. Seed N similar candidate memories under one user_id.
  2. Run ContextInjector.inject() TWICE against the same seeded store:
       Pass A: static similarity_threshold forced to ~0.99 (admit ~none)
       Pass B: static similarity_threshold forced to 0.0   (admit all)
     Both use the STATIC gate (adaptive OFF) so the threshold is
     deterministic — no bandit exploration noise.
  3. Capture the injector gate-site log line
       "Injection gate for agent=%s: after_gate=%d (from %d candidates)"
     and the underlying
       "static retrieve gate: similarity_threshold=%.3f kept %d/%d"
     for each pass, and compare after_gate counts.

EVIDENCE SOURCE: the gate-site log lines above (captured via a logging
handler on the aios.memory loggers). NOT results_*.json.

Run: .venv/bin/python scripts/verify_retrieve_threshold_causal.py
"""
import logging
import os
import re
import sys
import time

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# Capture aios.memory.* logs (manager gate lines + injector gate-site).
_CAP: list[str] = []


class _Cap(logging.Handler):
    def emit(self, record):
        _CAP.append(record.getMessage())


def _install_capture():
    for name in ("aios.memory.manager", "aios.memory.context_injector"):
        lg = logging.getLogger(name)
        lg.setLevel(logging.INFO)
        lg.addHandler(_Cap())


from aios.config.config_manager import config as global_config
from aios.memory.manager import MemoryManager
from aios.memory.context_injector import ContextInjector
from aios.syscall.memory import MemorySyscall
from cerebrum.memory.apis import MemoryQuery
from cerebrum.llm.apis import LLMQuery


USER = f"st10_user_{int(time.time())}"

# Similar-but-distinct candidate memories: all about the same project so
# they cluster in embedding space (threshold choice will visibly matter).
CANDIDATES = [
    "The user is building a REST API for a weather forecasting service.",
    "The user's weather API project uses FastAPI and PostgreSQL.",
    "The user is working on rate limiting for the weather API endpoints.",
    "The user wants to add caching to the weather forecast API.",
    "The user is deploying the weather API service to AWS.",
]
QUERY_TEXT = "What should I focus on for my weather API project?"


def _static_cfg(sim_threshold: float) -> dict:
    # novelty_threshold is the ADD gate: admit iff max_sim_to_existing <
    # threshold. Set it HIGH (0.999) so ALL seed writes are admitted —
    # otherwise nothing gets stored and there is nothing to retrieve.
    # redundancy kept permissive (0.999 => drop almost nothing) so we
    # isolate the SIMILARITY (retrieve) gate's effect.
    return {
        "enabled": True,
        "novelty_threshold": {"default": 0.999, "overrides": []},
        "similarity_threshold": {"default": sim_threshold, "overrides": []},
        "redundancy_threshold": {"default": 0.999, "overrides": []},
    }


def _build_manager(sim_threshold: float) -> MemoryManager:
    mem_cfg = dict(global_config.config.get("memory", {}))
    mem_cfg["provider"] = "in-house"
    mem_cfg["adaptive_policy"] = {"enabled": False, "alpha": 1.0}
    mem_cfg["static_thresholds"] = _static_cfg(sim_threshold)
    # Subtask 6: select the static policy explicitly (a base config.yaml
    # carrying gate_policy.mode=linucb would otherwise override intent).
    mem_cfg["gate_policy"] = {"mode": "static"}
    # injector config: permissive relevance so the injector's OWN
    # fixed filters don't confound the gate's effect. High max so the
    # gate, not max_memories, is what varies survivors.
    mem_cfg["auto_inject"] = True
    mem_cfg["relevance_threshold"] = 0.0
    mem_cfg["max_injected_memories"] = 50
    mem_cfg["max_memory_tokens"] = 100000
    global_config.config["memory"] = mem_cfg
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto
    return MemoryManager(log_mode="console")


def _seed(manager, user_id):
    for i, content in enumerate(CANDIDATES):
        q = MemoryQuery(
            operation_type="add_memory",
            params={
                "content": content,
                "context": "conversation",
                "category": "conversation",
                "metadata": {
                    "user_id": user_id,
                    "owner_agent": "assistant_agent",
                    "memory_type": "conversation",
                    "sharing_policy": "private",
                },
            },
        )
        manager.address_request(MemorySyscall("assistant_agent", q))


def _run_pass(sim_threshold: float, user_id: str):
    """Seed + inject under a forced similarity threshold; return the
    (candidate_count, after_gate) parsed from the gate-site log."""
    _CAP.clear()
    mgr = _build_manager(sim_threshold)
    _seed(mgr, user_id)

    cfg = {
        "auto_inject": True, "relevance_threshold": 0.0,
        "max_injected_memories": 50, "max_memory_tokens": 100000,
    }
    inj = ContextInjector(mgr, cfg)
    # clear seed-time logs; keep only the inject() pass
    _CAP.clear()
    q = LLMQuery(messages=[{"role": "user", "content": QUERY_TEXT}],
                 action_type="chat")
    inj.inject("assistant_agent", q, user_id=user_id, trial_id=None)

    gate_line = next(
        (m for m in _CAP if m.startswith("Injection gate for agent")),
        None,
    )
    static_line = next(
        (m for m in _CAP
         if "static retrieve gate: similarity_threshold" in m),
        None,
    )
    after_gate = candidate = None
    if gate_line:
        mm = re.search(r"after_gate=(\d+) \(from (\d+) candidates\)",
                       gate_line)
        if mm:
            after_gate, candidate = int(mm.group(1)), int(mm.group(2))
    return {
        "sim_threshold": sim_threshold,
        "candidate_count": candidate,
        "after_gate": after_gate,
        "gate_line": gate_line,
        "static_line": static_line,
    }


def main():
    _install_capture()
    print(f"user_id={USER}\ncandidates seeded per pass: {len(CANDIDATES)}\n")

    # Pass A: near-1.0 -> admit almost none
    A = _run_pass(0.99, USER + "_hi")
    print("PASS A (similarity_threshold=0.99, admit ~none):")
    print(f"  static gate line: {A['static_line']}")
    print(f"  injector gate-site: {A['gate_line']}")
    print(f"  -> candidate_count={A['candidate_count']} "
          f"after_gate={A['after_gate']}\n")

    # Pass B: 0.0 -> admit all
    B = _run_pass(0.0, USER + "_lo")
    print("PASS B (similarity_threshold=0.00, admit all):")
    print(f"  static gate line: {B['static_line']}")
    print(f"  injector gate-site: {B['gate_line']}")
    print(f"  -> candidate_count={B['candidate_count']} "
          f"after_gate={B['after_gate']}\n")

    # ---- Comparison / assertions ----
    ok = True
    if A["after_gate"] is None or B["after_gate"] is None:
        print("FAIL: gate-site log not captured for one/both passes")
        ok = False
    else:
        if not (A["after_gate"] < B["after_gate"]):
            print(f"FAIL: expected A.after_gate < B.after_gate, got "
                  f"{A['after_gate']} vs {B['after_gate']}")
            ok = False
        if B["after_gate"] < (B["candidate_count"] or 0):
            print("NOTE: low-threshold pass dropped some (redundancy or "
                  "no-similarity), still expected to exceed high-threshold")

    print("=" * 60)
    if ok:
        print(f"PASS: similarity_threshold causally changes injected "
              f"count. high(0.99) after_gate={A['after_gate']} < "
              f"low(0.00) after_gate={B['after_gate']}, from "
              f"{A['candidate_count']}/{B['candidate_count']} candidates.")
        print("Evidence: kernel gate-site log ('Injection gate ... "
              "after_gate=N') + static gate line — NOT results_*.json.")
        print("LIMITATION: counts-only. The gate-site log carries "
              "after_gate/candidate counts, not per-memory identities, "
              "so this proves the causal count effect, not which "
              "specific memories survived (content-level diff is a "
              "nice-to-have, not done here).")
    else:
        print("VERIFICATION FAILED (see above).")
        sys.exit(1)


if __name__ == "__main__":
    main()

"""Subtask 12 verification — matched-seed three-condition comparison.

Closes the project's core claim: kernel_shared / kernel_shared_tuned /
kernel_shared_adaptive genuinely differ in injected content + write
admission, compared on IDENTICAL seed input (a first for this project —
prior runs used different seeds per condition, invalidating cross-
condition comparison).

In-process, real MemoryManager + real InHouseProvider (embedding-based;
no kernel server / Ollama), same pattern as Subtasks 10-11. Evidence =
kernel-log gate-site lines + policy_trials-equivalent arm capture, NOT
results_*.json.

Conditions (differ ONLY in kernel gating config — client input identical):
  kernel_shared          : adaptive OFF, static OFF  -> NO gate
  kernel_shared_tuned    : static ON (fixed threshold)
  kernel_shared_adaptive : adaptive ON (LinUCB bandit)

Run: .venv/bin/python scripts/verify_three_tier_matched_seed.py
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
from aios.memory.policy import PolicyManager
from aios.syscall.memory import MemorySyscall
from cerebrum.memory.apis import MemoryQuery
from cerebrum.llm.apis import LLMQuery


# ---- MATCHED SEED: identical corpus + query sequence for all conditions ----
SEED_MEMORIES = [
    "The user is building a REST API for weather forecasting.",
    "The user's weather API uses FastAPI and PostgreSQL.",
    "The user is adding rate limiting to the weather API.",
    "The user wants caching for the weather forecast endpoints.",
    "The user is deploying the weather API to AWS.",
    "The user prefers Python type hints throughout the codebase.",
    "The user asked about monitoring and observability for the API.",
    "The user is considering GraphQL as an alternative to REST.",
]
# Query sequence replayed per condition — enough trials to move the
# bandit off cold-start (Subtask 11 saw arm 0 for 5 calls; use 20).
QUERIES = [
    "What should I focus on for my weather API?",
    "How do I improve API performance?",
    "What about deployment strategy?",
    "Any advice on caching?",
    "How should I handle rate limits?",
] * 4  # 20 trials


def _base_mem_cfg():
    mem = dict(global_config.config.get("memory", {}))
    mem["provider"] = "in-house"
    mem["auto_inject"] = True
    mem["relevance_threshold"] = 0.0     # isolate the gate, not injector filters
    mem["max_injected_memories"] = 50
    mem["max_memory_tokens"] = 100000
    return mem


def _apply_cfg(mem):
    global_config.config["memory"] = mem
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto


def _build(condition):
    mem = _base_mem_cfg()
    if condition == "kernel_shared":
        mem["adaptive_policy"] = {"enabled": False, "alpha": 1.0}
        mem.pop("static_thresholds", None)
        # Subtask 6: select the gate policy explicitly per condition so
        # a base config.yaml carrying gate_policy.mode=linucb does not
        # override this script's intent.
        mem["gate_policy"] = {"mode": "none"}
    elif condition == "kernel_shared_tuned":
        mem["adaptive_policy"] = {"enabled": False, "alpha": 1.0}
        # fixed tuned-ish thresholds: mid similarity so SOME survive
        mem["static_thresholds"] = {
            "enabled": True,
            "novelty_threshold": {"default": 0.999, "overrides": []},
            "similarity_threshold": {"default": 0.5, "overrides": []},
            "redundancy_threshold": {"default": 0.999, "overrides": []},
        }
        mem["gate_policy"] = {"mode": "static"}
    elif condition == "kernel_shared_adaptive":
        mem["adaptive_policy"] = {"enabled": True, "alpha": 1.0}
        mem.pop("static_thresholds", None)
        mem["gate_policy"] = {"mode": "linucb"}
    _apply_cfg(mem)
    return MemoryManager(log_mode="console")


def _seed(mgr, user_id):
    # novelty 0.999 (or adaptive) — seed writes; count how many admit.
    admitted = 0
    for c in SEED_MEMORIES:
        q = MemoryQuery(operation_type="add_memory", params={
            "content": c, "context": "conversation",
            "category": "conversation",
            "metadata": {"user_id": user_id,
                         "owner_agent": "assistant_agent",
                         "memory_type": "conversation",
                         "sharing_policy": "private"}})
        r = mgr.address_request(MemorySyscall("assistant_agent", q))
        if getattr(r, "memory_id", None) is not None:
            admitted += 1
    return admitted


def _parse_after_gate(msg):
    m = re.search(r"after_gate=(\d+) \(from (\d+) candidates\)", msg)
    return (int(m.group(1)), int(m.group(2))) if m else (None, None)


def _run_condition(condition):
    from aios.memory.context_injector import ContextInjector
    user = f"st12_{condition}_{int(time.time())}"
    mgr = _build(condition)

    # capture adaptive novelty/retrieve arm selections across trials
    arm_log = {"novelty_threshold": [], "similarity_threshold": []}
    # Subtask 6: the PolicyManager now lives on the LinUCB gate policy
    # (only present in the adaptive condition).
    _pol = getattr(getattr(mgr, "gate_policy", None), "policy", None)
    if _pol is not None:
        orig = _pol.select_threshold
        def spy(bandit, llm, tt, _orig=orig):
            val, arm, ctx = _orig(bandit, llm, tt)
            if bandit in arm_log:
                arm_log[bandit].append(arm)
            return val, arm, ctx
        _pol.select_threshold = spy

    seed_admitted = _seed(mgr, user)

    cfg = {"auto_inject": True, "relevance_threshold": 0.0,
           "max_injected_memories": 50, "max_memory_tokens": 100000}
    inj = ContextInjector(mgr, cfg)

    after_gates = []
    for i, qt in enumerate(QUERIES):
        _CAP.clear()
        q = LLMQuery(messages=[{"role": "user", "content": qt}],
                     action_type="chat")
        inj.inject("assistant_agent", q, user_id=user, trial_id=str(i))
        # Adaptive ONLY: feed a reward per trial so the bandit actually
        # learns/explores (without reward, LinUCB select_arm returns the
        # same argmax every trial — it moves off arm 0 via A-matrix
        # updates in report_reward, not via select alone). Vary the
        # reward a little so updates aren't all identical. This mirrors
        # the real harness's report_reward call; it is NOT needed for
        # the non-adaptive conditions.
        if condition == "kernel_shared_adaptive":
            reward = 3.0 + (i % 3)  # 3,4,5 cycling — plausible judge scores
            mgr.report_reward([], float(reward), {"trial_id": str(i)})
        gate_line = next((m for m in _CAP
                          if m.startswith("Injection gate for agent")),
                         None)
        if gate_line:
            ag, cand = _parse_after_gate(gate_line)
            after_gates.append(ag)
        else:
            # kernel_shared: no gate line at all (flags off) — the
            # injector's own filters still run; count survivors via the
            # "Injected N memories" line instead.
            inj_line = next((m for m in _CAP
                             if m.startswith("Injected ")), None)
            mm = re.search(r"Injected (\d+) memories", inj_line or "")
            after_gates.append(int(mm.group(1)) if mm else 0)
    return {"condition": condition, "seed_admitted": seed_admitted,
            "after_gates": after_gates, "arm_log": arm_log,
            "n_seed": len(SEED_MEMORIES)}


def main():
    _install_capture()
    print(f"MATCHED SEED: {len(SEED_MEMORIES)} memories, "
          f"{len(QUERIES)} query-trials — identical across all 3 "
          f"conditions.\n")

    results = {}
    for cond in ("kernel_shared", "kernel_shared_tuned",
                 "kernel_shared_adaptive"):
        r = _run_condition(cond)
        results[cond] = r
        ag = r["after_gates"]
        distinct = sorted(set(ag))
        print(f"=== {cond} ===")
        print(f"  seed writes admitted: {r['seed_admitted']}/{r['n_seed']}")
        print(f"  per-trial injected/after_gate counts ({len(ag)} trials): {ag}")
        print(f"  distinct counts observed: {distinct}")
        if cond == "kernel_shared_adaptive":
            nov = r["arm_log"]["novelty_threshold"]
            sim = r["arm_log"]["similarity_threshold"]
            print(f"  novelty arms selected: {nov}")
            print(f"  similarity arms selected: {sim}")
            print(f"  distinct novelty arms: {sorted(set(nov))}; "
                  f"distinct similarity arms: {sorted(set(sim))}")
        print()

    # ---- Analysis ----
    ks = results["kernel_shared"]["after_gates"]
    kt = results["kernel_shared_tuned"]["after_gates"]
    ka = results["kernel_shared_adaptive"]["after_gates"]
    print("=" * 64)
    print("ANALYSIS (plain — separation OR lack thereof reported as-is):")

    # 1. kernel_shared unfiltered = highest/most stable injection
    ks_mode = max(set(ks), key=ks.count)
    kt_mode = max(set(kt), key=kt.count)
    print(f"- kernel_shared injected count (no gate): mode={ks_mode}, "
          f"range={min(ks)}-{max(ks)}")
    print(f"- kernel_shared_tuned injected count (fixed thr): mode={kt_mode}, "
          f"range={min(kt)}-{max(kt)}")
    print(f"- kernel_shared_adaptive injected count: range={min(ka)}-{max(ka)}, "
          f"distinct={sorted(set(ka))}")

    # 2. tuned should filter fewer-or-equal than shared (gate removes some)
    tuned_filters = kt_mode <= ks_mode
    print(f"- tuned filters <= shared (gate removes candidates): "
          f"{tuned_filters} ({kt_mode} <= {ks_mode})")

    # 3. adaptive moved off cold-start arm 0?
    nov_arms = results["kernel_shared_adaptive"]["arm_log"]["novelty_threshold"]
    sim_arms = results["kernel_shared_adaptive"]["arm_log"]["similarity_threshold"]
    moved = (len(set(nov_arms)) > 1) or (len(set(sim_arms)) > 1)
    print(f"- adaptive moved off cold-start (arm 0 only)? {moved} "
          f"(novelty distinct={sorted(set(nov_arms))}, "
          f"similarity distinct={sorted(set(sim_arms))})")

    # 4. are the three conditions distinguishable?
    shared_vs_tuned = (ks_mode != kt_mode) or (sorted(set(ks)) != sorted(set(kt)))
    adaptive_varies = len(set(ka)) > 1
    print(f"- kernel_shared vs kernel_shared_tuned distinguishable: "
          f"{shared_vs_tuned}")
    print(f"- kernel_shared_adaptive count varies across trials: "
          f"{adaptive_varies}")

    print("=" * 64)
    print("VERDICT:")
    if shared_vs_tuned and tuned_filters:
        print("  * shared vs tuned: SEPARATE (tuned gate filters what "
              "shared injects unfiltered).")
    else:
        print("  * shared vs tuned: NOT cleanly separated — see counts "
              "above (reported, not smoothed).")
    if moved:
        print("  * adaptive: moved off cold-start arm 0 within the run.")
    else:
        print("  * adaptive: DID NOT move off arm 0 in this many trials "
              "(cold-start persists — reported plainly; may need more "
              "trials/reward signal).")
    if adaptive_varies:
        print("  * adaptive: injected count VARIES across trials (bandit "
              "threshold changes are causal on injection).")
    else:
        print("  * adaptive: injected count CONSTANT across trials "
              "(either arm stable or thresholds all admit same set — "
              "reported plainly).")


if __name__ == "__main__":
    main()

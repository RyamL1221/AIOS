"""New project Subtask 1 — characterize max_sim vs novelty threshold.

Question: does max_sim (the similarity that triggers a novelty REJECT)
shift systematically with the threshold that produced the reject? If so,
a max_sim-based reject reward (the S5 "variance" lever) could be biased
toward/against arms independent of arm quality — the circularity risk.

Method (in-process, real MemoryManager + InHouseProvider; STATIC novelty
gate so the threshold is PINNED and deterministic per pass — no bandit
exploration). For each threshold value (the ACTION_SPACES novelty arms),
run the SAME content stream through a fresh store and record, for every
reject, (threshold, max_sim). Report per-threshold max_sim stats.

Two effects are deliberately separable here:
  (A) admit-rule effect: admit iff max_sim < threshold, so a stricter
      (lower) threshold rejects candidates with LOWER max_sim too — the
      rejected population's max_sim floor tracks the threshold.
  (B) store-density effect: lower threshold admits fewer -> sparser
      store -> later candidates have fewer/closer neighbors -> different
      max_sim distribution. We use a FRESH store per threshold and the
      same content order so (B) is realized naturally per pass.

Run: .venv/bin/python -u scripts/characterize_maxsim_vs_threshold.py
"""
import os
import sys
import statistics as st

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import logging
logging.disable(logging.CRITICAL)

from aios.config.config_manager import config as global_config
from aios.memory.manager import MemoryManager
from aios.memory.policy import PolicyManager
from aios.syscall.memory import MemorySyscall
from cerebrum.memory.apis import MemoryQuery

# Threshold points: the real novelty ACTION_SPACES arm values.
THRESHOLDS = PolicyManager.ACTION_SPACES["novelty_threshold"]

# Content with NATURAL variation: several loosely-related themes with
# paraphrases + some genuinely distinct items, so rejects span a
# realistic max_sim distribution (not a duplicate ceiling effect).
CONTENT = [
    "The user is building a weather forecasting REST API.",
    "The user's weather API uses FastAPI and PostgreSQL.",
    "Weather API needs rate limiting on the endpoints.",
    "The user wants caching for weather forecasts.",
    "The user is deploying the weather service to AWS.",
    "The user prefers Python with full type hints.",
    "The user writes unit tests with pytest.",
    "The user is learning Rust on the side.",
    "The user's team uses GitHub for code review.",
    "The user drinks too much coffee while coding.",
    "The weather API should support GraphQL too.",
    "Caching strategy for weather data uses Redis.",
    "The user set up CI with GitHub Actions.",
    "The user is refactoring the auth module.",
    "Auth module needs OAuth2 support.",
    "The user is documenting the API with OpenAPI.",
    "The user wants better observability and tracing.",
    "The user is on a small platform engineering team.",
    "The weather API rate limit is 100 req/min.",
    "The user prefers dark mode in the editor.",
]


def _build_static(novelty_threshold: float) -> MemoryManager:
    mem = dict(global_config.config.get("memory", {}))
    mem["provider"] = "in-house"
    mem["adaptive_policy"] = {"enabled": False, "alpha": 1.0}
    mem["static_thresholds"] = {
        "enabled": True,
        "novelty_threshold": {"default": novelty_threshold, "overrides": []},
        "similarity_threshold": {"default": 0.0, "overrides": []},
        "redundancy_threshold": {"default": 0.999, "overrides": []},
    }
    # Subtask 6: select the static policy explicitly (a base config.yaml
    # carrying gate_policy.mode=linucb would otherwise override intent).
    mem["gate_policy"] = {"mode": "static"}
    global_config.config["memory"] = mem
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto
    return MemoryManager(log_mode="console")


def _run_threshold(thr, user_id):
    """Run the content stream through a fresh store pinned at `thr`.
    Capture (max_sim) for every REJECT, plus admit/reject counts.
    Spy on the STATIC novelty gate's internal probe to read max_sim."""
    mgr = _build_static(thr)
    rejects_maxsim = []
    admits = 0
    rejects = 0

    # Spy the static novelty gate to capture (admit, max_sim). It calls
    # _candidate_novelty_probe internally (Subtask 6: still on the
    # manager); wrap that to record max_sim and pair it with the
    # address_request outcome. (Post-refactor the static novelty
    # decision is made by StaticPolicy.decide via the manager, but the
    # probe the manager runs is unchanged, so this spy is unaffected.)
    orig_probe = mgr._candidate_novelty_probe
    last = {"max_sim": None}

    def probe_spy(content, uid, memory_type, _o=orig_probe):
        ms, ht = _o(content, uid, memory_type)
        last["max_sim"] = ms
        return ms, ht
    mgr._candidate_novelty_probe = probe_spy

    for c in CONTENT:
        q = MemoryQuery(operation_type="add_memory", params={
            "content": c, "context": "conversation",
            "category": "conversation",
            "metadata": {"user_id": user_id, "owner_agent": "agent",
                         "memory_type": "conversation",
                         "sharing_policy": "private"}})
        last["max_sim"] = None
        r = mgr.address_request(MemorySyscall("agent", q))
        if getattr(r, "memory_id", None) is None \
                and getattr(r, "success", None) is True:
            rejects += 1
            if last["max_sim"] is not None:
                rejects_maxsim.append(last["max_sim"])
        elif getattr(r, "memory_id", None) is not None:
            admits += 1
    return admits, rejects, rejects_maxsim


def main():
    import time
    print("=" * 74)
    print("max_sim vs novelty THRESHOLD — reject-population characterization")
    print("=" * 74)
    print(f"content items per pass: {len(CONTENT)} (natural variation)")
    print("STATIC novelty gate, threshold PINNED per pass, fresh store each.\n")
    print(f"{'thr':>5} | {'admits':>6} | {'rejects':>7} | "
          f"{'reject max_sim: mean':>20} | {'median':>7} | "
          f"{'min':>5} | {'max':>5}")
    print("-" * 74)
    rows = []
    base = int(time.time())
    for i, thr in enumerate(THRESHOLDS):
        a, rj, ms = _run_threshold(thr, f"maxsim_{base}_{i}")
        if ms:
            mean = st.mean(ms); med = st.median(ms)
            mn, mx = min(ms), max(ms)
        else:
            mean = med = mn = mx = float("nan")
        rows.append((thr, a, rj, mean, med, mn, mx, len(ms)))
        print(f"{thr:5.2f} | {a:6d} | {rj:7d} | {mean:20.4f} | "
              f"{med:7.4f} | {mn:5.2f} | {mx:5.2f}")

    # trend analysis: correlate threshold vs mean reject max_sim
    valid = [(t, m) for (t, a, rj, m, md, mn, mx, n) in rows
             if m == m]  # drop nan
    print("\nTREND:")
    if len(valid) >= 3:
        ts = [t for t, _ in valid]
        ms_ = [m for _, m in valid]
        import numpy as np
        r = float(np.corrcoef(ts, ms_)[0, 1])
        lo_mean = valid[0][1]
        hi_mean = valid[-1][1]
        print(f"  corr(threshold, mean reject max_sim) = {r:+.3f}")
        print(f"  mean reject max_sim at thr={valid[0][0]:.2f}: "
              f"{lo_mean:.4f}")
        print(f"  mean reject max_sim at thr={valid[-1][0]:.2f}: "
              f"{hi_mean:.4f}")
        print(f"  difference (hi thr - lo thr): {hi_mean - lo_mean:+.4f}")
    else:
        print("  too few thresholds produced rejects to trend "
              f"(only {len(valid)}). Report as inconclusive.")

    print("\n(interpretation in the design doc)")


if __name__ == "__main__":
    main()

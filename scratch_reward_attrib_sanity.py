"""
Sanity check for the equal-split reward attribution fix (Subtask 2).

Real MemoryManager with adaptive policy enabled. Records multiple
bandit decisions across multiple memory_ids for one trial, then calls
report_reward and confirms:
  1. Each credited decision receives reward_value / N (split), NOT the
     full reward_value (old v1 behavior).
  2. The split rewards SUM to the original trial reward_value
     (conservation), instead of N * reward_value.
  3. After PolicyManager.update's r/JUDGE_MAX_SCORE normalization, the
     value reaching each LinUCB bandit is the split reward / 5.0 —
     sensible and in-range, no re-tuning needed.
  4. pop-on-reward mechanics preserved: pending map is emptied for the
     rewarded memory_ids.
  5. Multi-trial differentiation: a high-reward trial and a low-reward
     trial produce different per-decision rewards.

Usage:
    .venv/bin/python scratch_reward_attrib_sanity.py
"""
import numpy as np

from aios.memory.manager import MemoryManager
from aios.memory.policy import JUDGE_MAX_SCORE


def build_manager():
    # Bypass __init__ dependencies (config/provider) — construct a bare
    # manager and wire only the adaptive-policy pieces we exercise.
    mgr = MemoryManager.__new__(MemoryManager)
    mgr._adaptive_enabled = True
    mgr._pending_reward_decisions = {}
    mgr.policy_logger = None
    from aios.memory.policy import PolicyManager
    mgr.policy = PolicyManager(alpha=1.0)
    return mgr


def install_spy(mgr):
    """Wrap PolicyManager.update to record the raw reward passed in and
    the normalized reward that reaches the bandit."""
    calls = []
    real_update = mgr.policy.update

    def spy(bandit_name, arm_index, context_vector, reward_value):
        calls.append({
            "bandit": bandit_name,
            "arm": arm_index,
            "raw_reward_in": float(reward_value),
            "normalized": float(reward_value) / JUDGE_MAX_SCORE,
        })
        return real_update(
            bandit_name, arm_index, context_vector, reward_value
        )

    mgr.policy.update = spy
    return calls


def seed_decisions(mgr):
    """Record a realistic multi-decision trial:
      - memA: novelty decision (add time)
      - memB: similarity + redundancy decisions (retrieve time)
    => 3 total decisions across 2 memory_ids for one trial.
    """
    ctx = np.array([1.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0])
    mgr._record_decision(
        "memA", ("novelty_threshold", 2, ctx, "trial-1"))
    mgr._record_decision(
        "memB", ("similarity_threshold", 3, ctx, "trial-1"))
    mgr._record_decision(
        "memB", ("redundancy_threshold", 1, ctx, "trial-1"))


def main():
    print("=" * 66)
    print("CHECK: equal-split attribution for a 3-decision trial")
    print("=" * 66)
    mgr = build_manager()
    calls = install_spy(mgr)
    seed_decisions(mgr)

    reward = 4.0
    n_expected = 3
    mgr.report_reward(
        memory_ids_involved=["memA", "memB"],
        reward_value=reward,
        trial_metadata={"trial_id": "trial-1"},
    )

    print(f"\ntrial reward_value = {reward}, decisions credited = "
          f"{len(calls)} (expected {n_expected})")
    per = [c["raw_reward_in"] for c in calls]
    print(f"per-decision raw reward passed to update: {per}")
    print(f"expected split = {reward}/{n_expected} = "
          f"{reward/n_expected:.4f}")
    total = sum(per)
    print(f"sum of per-decision rewards = {total:.4f} "
          f"(v1 would be {reward*n_expected:.1f}; conserved should be "
          f"{reward:.1f})")
    for c in calls:
        print(f"  {c['bandit']:<22} arm={c['arm']} "
              f"raw_in={c['raw_reward_in']:.4f} "
              f"normalized(/{JUDGE_MAX_SCORE})={c['normalized']:.4f}")

    ok_split = all(abs(p - reward / n_expected) < 1e-9 for p in per)
    ok_conserve = abs(total - reward) < 1e-9
    ok_pop = mgr._pending_reward_decisions == {}
    ok_norm = all(0.0 <= c["normalized"] <= 1.0 for c in calls)

    # Multi-trial differentiation.
    print("\n" + "=" * 66)
    print("CHECK: high vs low reward trials differentiate")
    print("=" * 66)
    mgr2 = build_manager()
    calls2 = install_spy(mgr2)
    seed_decisions(mgr2)
    mgr2.report_reward(["memA", "memB"], 5.0, {"trial_id": "hi"})
    hi = calls2[0]["raw_reward_in"]
    mgr3 = build_manager()
    calls3 = install_spy(mgr3)
    seed_decisions(mgr3)
    mgr3.report_reward(["memA", "memB"], 1.0, {"trial_id": "lo"})
    lo = calls3[0]["raw_reward_in"]
    print(f"  high trial (5.0/3 decisions) per-decision = {hi:.4f}")
    print(f"  low  trial (1.0/3 decisions) per-decision = {lo:.4f}")
    ok_diff = hi > lo

    print("\n" + "#" * 66)
    print("SANITY RESULT")
    print("#" * 66)
    results = {
        "even_split (each == reward/N)": ok_split,
        "conservation (sum == reward)": ok_conserve,
        "pop-on-reward preserved": ok_pop,
        "normalized in [0,1]": ok_norm,
        "hi/lo differentiate": ok_diff,
    }
    for k, v in results.items():
        print(f"  {k:<34}: {'PASS' if v else 'FAIL'}")
    print("\nOVERALL:", "PASS" if all(results.values()) else "FAIL")


if __name__ == "__main__":
    main()

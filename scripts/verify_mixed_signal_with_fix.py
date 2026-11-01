"""reject-reward-variance Subtask 5 (HEADLINE) — mixed-signal probe with
the REAL combined fix (percentile-rank reward + 0.15 subsampling) in the
loop.

Direct successor to the prior project's
verify_mixed_signal_differentiation.py, which found the FIXED reject
reward SWAMPED the admit signal (92% compression, +0.73 corr) at the
realistic ~11:1 reject:admit ratio. Here the reject stream routes through
the ACTUAL current code path — MemoryManager._reward_novelty_reject ->
_confidence_scaled_reject_reward (percentile-rank) + the subsampling gate
-> policy.update — NOT a simulated fixed value. The admit stream is the
SAME synthetic, variable, arm-differentiated stream the prior probe used,
so the comparison is apples-to-apples.

CONTROL = admit stream only (reject-free), same as prior project.
MIXED   = admit stream + real reject stream (variable reward + subsample).
Metrics = mean_est per arm, spread (max-min), corr(mean_est, TRUE arm
quality) — same as prior project.

Run: .venv/bin/python -u scripts/verify_mixed_signal_with_fix.py
"""
import os
import sys
import random
from collections import defaultdict, deque

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np
from aios.memory.manager import MemoryManager
from aios.memory.policy import (
    PolicyManager, build_context_vector, CONTEXT_DIM, JUDGE_MAX_SCORE,
)

RNG = np.random.default_rng(1234)   # same seed intent as prior probe
N_REJECTS = 110
N_ADMIT_EVENTS = 10
ADMIT_MULTIPLIERS = [1, 5, 20]      # 10, 50, 200 admit events
SUBSAMPLE_P = 0.15                  # the shipped default

CTX = build_context_vector("gpt-4o", "profile")
ACTIONS = PolicyManager.ACTION_SPACES["novelty_threshold"]
N_ARMS = len(ACTIONS)

# same TRUE per-arm admit quality as prior probe: lower thr admits more,
# retrieved-and-useful more often -> higher judge-like reward.
TRUE_MU = np.linspace(4.5, 2.0, N_ARMS)


def _admit_reward(arm):
    return float(np.clip(RNG.normal(TRUE_MU[arm], 0.7), 1.0, 5.0))


def _make_mgr():
    """Real MemoryManager (via __new__) with the adaptive/reject-reward
    state wired, so _reward_novelty_reject runs the ACTUAL code path."""
    m = MemoryManager.__new__(MemoryManager)
    m.policy = PolicyManager(alpha=1.0)
    m.policy_logger = None
    m._novelty_reject_reward = 2.0
    m._reject_reward_sample_rate = SUBSAMPLE_P
    m._reject_sample_rng = random.Random(777)
    m._reject_maxsim_history = defaultdict(
        lambda: deque(maxlen=MemoryManager.REJECT_HISTORY_CAP))
    return m


def _synthetic_reject_maxsim(arm):
    """A plausible max_sim for a reject at this arm. Per Subtask 1, a
    reject requires max_sim >= threshold, and rejects cluster just above
    the bar up to ~0.8. Draw uniformly in [threshold, 0.85] so the
    percentile-rank has real within-arm spread to work with."""
    thr = ACTIONS[arm]
    lo = thr
    hi = max(thr + 0.05, 0.85)
    return float(RNG.uniform(lo, hi))


def _run(n_admit_events, with_rejects):
    m = _make_mgr()
    b = m.policy._bandits["novelty_threshold"]
    admit_events = [(i % N_ARMS, "admit") for i in range(n_admit_events)]
    events = list(admit_events)
    if with_rejects:
        events += [(i % N_ARMS, "reject") for i in range(N_REJECTS)]
    RNG.shuffle(events)
    n_reject_updates = 0
    for arm, kind in events:
        if kind == "admit":
            # admit path: direct bandit update with the variable reward
            # (mirrors the prior probe's control; report_reward is the
            # real admit path but it just calls policy.update per decision)
            b.update(arm, CTX, _admit_reward(arm))
        else:
            # reject path: THE REAL CODE PATH (percentile-rank + subsample)
            ms = _synthetic_reject_maxsim(arm)
            before = b.update_count
            decision = ("novelty_threshold", arm, CTX, None, ms, ACTIONS[arm])
            m._reward_novelty_reject(decision, "conversation")
            if b.update_count > before:
                n_reject_updates += 1
    means = b.arm_mean_estimates(CTX)
    return means, n_reject_updates


def _spread(means):
    return float(np.max(means) - np.min(means))


def _corr(means):
    tm = TRUE_MU / JUDGE_MAX_SCORE
    if np.std(means) < 1e-9:
        return 0.0
    return float(np.corrcoef(means, tm)[0, 1])


def main():
    print("=" * 72)
    print("MIXED-SIGNAL WITH COMBINED FIX (percentile-rank + subsample "
          f"p={SUBSAMPLE_P}) — reject-reward-variance S5 HEADLINE")
    print("=" * 72)
    print("reject stream routed through REAL _reward_novelty_reject "
          "(not a simulated fixed value).")
    print(f"admit stream: variable N(mu_arm,0.7) clip[1,5], mu "
          f"{TRUE_MU[0]:.1f}->{TRUE_MU[-1]:.1f}; TRUE: arm0 best.\n")
    print("PRIOR PROJECT (fixed reward) at realistic ratio: SWAMPED — "
          "92% compression, +0.73 corr.\n")

    for mult in ADMIT_MULTIPLIERS:
        n_admit = N_ADMIT_EVENTS * mult
        mix, n_rej_upd = _run(n_admit, with_rejects=True)
        ctl, _ = _run(n_admit, with_rejects=False)
        raw_ratio = N_REJECTS / n_admit
        eff_ratio = n_rej_upd / n_admit
        cs, ms = _spread(ctl), _spread(mix)
        comp = (1 - ms / cs) * 100 if cs > 1e-9 else 0.0
        cc, mc = _corr(ctl), _corr(mix)
        print(f"--- admit={n_admit}  raw reject:admit={raw_ratio:.2f}:1  "
              f"EFFECTIVE (post-subsample) reject-update:admit="
              f"{eff_ratio:.2f}:1  ({n_rej_upd} reject-updates) ---")
        print(f"  arm | thr  | CONTROL mean | MIXED mean | Δ")
        for a in range(N_ARMS):
            print(f"  {a:3d} | {ACTIONS[a]:.2f} | {ctl[a]:12.4f} | "
                  f"{mix[a]:10.4f} | {mix[a]-ctl[a]:+.4f}")
        print(f"  spread CONTROL={cs:.4f}  MIXED={ms:.4f}  "
              f"compression={comp:.0f}%")
        print(f"  corr(mean_est, TRUE): CONTROL={cc:+.3f}  MIXED={mc:+.3f}")
        if ms >= 0.6 * cs and mc >= 0.7:
            v = "FULL/NEAR-FULL differentiation preserved"
        elif ms >= 0.15 * cs and mc >= 0.4:
            v = "PARTIAL (compressed but present/ordered)"
        else:
            v = "SWAMPED (flattened / ordering lost)"
        print(f"  -> {v}")
        if abs(mult - 1) < 1e-9:
            print(f"  *** REALISTIC POINT: prior FIXED reward here was "
                  f"92% compression / +0.73 corr (SWAMPED). ***")
        print()


if __name__ == "__main__":
    main()

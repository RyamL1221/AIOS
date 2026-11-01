"""reject-reward-variance Subtask 6 — two required checks.

CHECK A: real-mechanics decoupling. Drive a SINGLE long-running
MemoryManager (real _confidence_scaled_reject_reward + bounded per-arm
rolling history + live subsampling) through mixed cross-arm reject
traffic, recording (threshold-of-reject, assigned-reward) as they
actually occur. Compute corr(threshold, assigned reward). Compare to
Subtask 2's isolated-probe +0.10.

CHECK B: low-admit correlation-drop mechanism. Re-run Subtask 5's
10-admit mixed scenario across several seeds. For each arm, average
(MIXED mean_est - CONTROL mean_est) across seeds. If a SPECIFIC arm is
consistently pulled the same wrong direction -> systematic; if the
"wrong" arm changes seed to seed -> small-N noise.

Run: .venv/bin/python -u scripts/verify_decoupling_and_lowadmit_mechanism.py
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

CTX = build_context_vector("gpt-4o", "profile")
ACTIONS = PolicyManager.ACTION_SPACES["novelty_threshold"]
N_ARMS = len(ACTIONS)
TRUE_MU = np.linspace(4.5, 2.0, N_ARMS)


def _make_mgr(sample_rate=0.15, sample_seed=777):
    m = MemoryManager.__new__(MemoryManager)
    m.policy = PolicyManager(alpha=1.0)
    # capture assigned rewards via a policy_logger spy
    class _L:
        def __init__(self): self.rewards = []
        def log_select(self, *a, **k): pass
        def log_reward(self, tid, b, arm, r, mid, task_type=None):
            self.rewards.append((arm, r))
    m.policy_logger = _L()
    m._novelty_reject_reward = 2.0
    m._reject_reward_sample_rate = sample_rate
    m._reject_sample_rng = random.Random(sample_seed)
    m._reject_maxsim_history = defaultdict(
        lambda: deque(maxlen=MemoryManager.REJECT_HISTORY_CAP))
    return m


def _reject_maxsim(arm, rng):
    thr = ACTIONS[arm]
    return float(rng.uniform(thr, max(thr + 0.05, 0.85)))


# ---------------- CHECK A: real-mechanics decoupling ----------------
def check_a():
    print("=" * 70)
    print("CHECK A — real-mechanics decoupling (corr threshold vs "
          "assigned reward)")
    print("=" * 70)
    # sample_rate=1.0 so we CAPTURE a reward on every reject (we want the
    # reward-VALUE decoupling, and subsampling only drops rows uniformly
    # at random — it does not bias which threshold is captured). We also
    # run a subsampled pass to confirm the correlation is unchanged.
    for sr, label in [(1.0, "no subsample (capture all)"),
                      (0.15, "live subsample p=0.15")]:
        rng = np.random.default_rng(2024)
        m = _make_mgr(sample_rate=sr, sample_seed=999)
        # long run: many rejects across ALL arms, interleaved (live
        # cross-arm exploration order), one shared manager (shared
        # bounded per-arm history, exactly as in production).
        N = 3000
        arms_seq = [int(rng.integers(0, N_ARMS)) for _ in range(N)]
        pairs = []  # (threshold, assigned_reward)
        for arm in arms_seq:
            ms = _reject_maxsim(arm, rng)
            dec = ("novelty_threshold", arm, CTX, None, ms, ACTIONS[arm])
            before = len(m.policy_logger.rewards)
            m._reward_novelty_reject(dec, "conversation")
            if len(m.policy_logger.rewards) > before:
                a2, r = m.policy_logger.rewards[-1]
                pairs.append((ACTIONS[a2], r))
        ths = [t for t, _ in pairs]
        rws = [r for _, r in pairs]
        # only rows past cold-start (reward != fixed 2.0) carry rank info;
        # include all captured (cold-start rows are the fixed anchor and
        # are threshold-independent by definition, which is fine).
        corr = float(np.corrcoef(ths, rws)[0, 1]) if len(set(rws)) > 1 else 0.0
        n_nonfixed = sum(1 for r in rws if abs(r - 2.0) > 1e-9)
        print(f"  [{label}] captured rewards={len(pairs)}, "
              f"non-fixed(post-coldstart)={n_nonfixed}")
        print(f"    corr(threshold, assigned reward) = {corr:+.3f}  "
              f"(Subtask 2 isolated probe: +0.10)")
    print()


# ---------------- CHECK B: low-admit mechanism across seeds ----------
def _run_mixed_10admit(seed):
    """One 10-admit MIXED vs CONTROL run; return per-arm (mixed-control)
    mean_est delta. Uses the real reject code path."""
    rng = np.random.default_rng(seed)

    def admit_reward(arm):
        return float(np.clip(rng.normal(TRUE_MU[arm], 0.7), 1.0, 5.0))

    def run(with_rejects):
        m = _make_mgr(sample_rate=0.15, sample_seed=seed + 1)
        b = m.policy._bandits["novelty_threshold"]
        events = [(i % N_ARMS, "admit") for i in range(10)]
        if with_rejects:
            events += [(i % N_ARMS, "reject") for i in range(110)]
        rng2 = random.Random(seed + 2)
        rng2.shuffle(events)
        for arm, kind in events:
            if kind == "admit":
                b.update(arm, CTX, admit_reward(arm))
            else:
                ms = _reject_maxsim(arm, rng)
                m._reward_novelty_reject(
                    ("novelty_threshold", arm, CTX, None, ms, ACTIONS[arm]),
                    "conversation")
        return b.arm_mean_estimates(CTX)

    mix = run(True)
    ctl = run(False)
    return mix - ctl  # per-arm delta


def check_b():
    print("=" * 70)
    print("CHECK B — low-admit (10) correlation-drop: systematic vs "
          "random across seeds")
    print("=" * 70)
    seeds = list(range(1, 31))  # 30 seeds — enough to see if [1,5]
    #                             persists (systematic) or dissolves (noise)
    deltas = np.array([_run_mixed_10admit(s) for s in seeds])  # (seeds, arms)
    mean_delta = deltas.mean(axis=0)
    std_delta = deltas.std(axis=0)
    print(f"  seeds run: {seeds}")
    print(f"  arm | thr  | mean Δ(mixed-control) | std Δ | |mean|/std")
    for a in range(N_ARMS):
        md, sd = mean_delta[a], std_delta[a]
        ratio = abs(md) / sd if sd > 1e-9 else float("inf")
        flag = "  <== systematic?" if ratio > 1.0 and abs(md) > 0.3 else ""
        print(f"  {a:3d} | {ACTIONS[a]:.2f} | {md:+20.4f} | {sd:6.3f} | "
              f"{ratio:8.2f}{flag}")
    # IMPORTANT: every arm shows a NEGATIVE mean delta because the reject
    # band [1,3] sits BELOW the admit mean (~3.25), so reject updates pull
    # ALL arms' estimates down. A UNIFORM downward pull is a level shift
    # that does NOT harm ORDERING. The ordering-relevant question is
    # whether the pull is CORRELATED WITH TRUE QUALITY (i.e. pulls good
    # arms down more than bad arms, or vice versa) — that would misorder.
    tm = TRUE_MU / JUDGE_MAX_SCORE
    # per-seed: corr(per-arm delta, true quality). If systematically
    # misordering, this corr is consistently non-zero same-sign; if
    # noise, it varies around 0.
    per_seed_corr = []
    for i in range(len(seeds)):
        d = deltas[i]
        if np.std(d) > 1e-9:
            per_seed_corr.append(float(np.corrcoef(d, tm)[0, 1]))
    print(f"\n  ORDERING check — corr(per-arm pull, true quality) per seed:")
    print(f"    {[round(c, 2) for c in per_seed_corr]}")
    print(f"    mean={np.mean(per_seed_corr):+.3f}  "
          f"std={np.std(per_seed_corr):.3f}  "
          f"(near 0 + sign-varying => pull is quality-INDEPENDENT = a "
          f"level shift / noise, not a systematic misorder)")
    # after removing the uniform level shift, is any arm's RESIDUAL pull
    # consistent? residual = delta - mean(delta over arms), per seed.
    resid = deltas - deltas.mean(axis=1, keepdims=True)
    resid_mean = resid.mean(axis=0)
    resid_std = resid.std(axis=0)
    systematic = [a for a in range(N_ARMS)
                  if resid_std[a] > 1e-9
                  and abs(resid_mean[a]) / resid_std[a] > 1.0
                  and abs(resid_mean[a]) > 0.3]
    print(f"\n  RESIDUAL (level-shift-removed) per-arm pull:")
    print(f"  arm | thr  | resid mean | resid std | |mean|/std")
    for a in range(N_ARMS):
        rm, rs = resid_mean[a], resid_std[a]
        rr = abs(rm) / rs if rs > 1e-9 else float("inf")
        print(f"  {a:3d} | {ACTIONS[a]:.2f} | {rm:+10.4f} | {rs:9.3f} | "
              f"{rr:8.2f}")
    print(f"\n  arms with CONSISTENT residual (ordering-relevant) pull "
          f"(|mean|>0.3 and |mean|>std): {systematic}")
    # also: which arm is "most wrong" per seed — does its identity vary?
    # true order: lower arm index = higher quality. A misorder pull is a
    # NEGATIVE delta on a low arm or POSITIVE on a high arm.
    worst_arm_per_seed = [int(np.argmin(deltas[i])) for i in range(len(seeds))]
    print(f"  arm most pulled-DOWN per seed: {worst_arm_per_seed}")
    print(f"  distinct such arms across seeds: {sorted(set(worst_arm_per_seed))}")
    if systematic:
        print("\n  -> SYSTEMATIC component present (see flagged arms).")
    else:
        print("\n  -> NO consistent per-arm systematic pull; the "
              "'most-pulled' arm identity varies seed-to-seed "
              "=> small-sample reject noise, not a design flaw.")
    print()


if __name__ == "__main__":
    check_a()
    check_b()

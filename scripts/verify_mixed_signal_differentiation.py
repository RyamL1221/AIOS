"""New project Subtask 5 (primary) — mixed-signal differentiation probe.

Open question from Subtask 4: once a realistic, VARIABLE admit-retrieval
reward stream runs alongside the high-frequency, ZERO-variance reject
reward, does arm differentiation reappear, or does the reject signal
swamp it?

Method (in-process, real PolicyManager novelty bandit; no kernel needed
for the reward-math question — this is purely about whether LinUCB's
per-arm mean_est differentiates under the observed signal mix):

- Frequency mix from Subtask 4's ACTUAL observed run: ~110 rejects to
  ~10 admits (we use 110 reject events, 10 admit events).
- Reject events: fixed 2.0 (the shipped reject reward), applied to a
  spread of arms (rejects hit whatever arm is selected; we spread them
  across all arms to model "reject traffic touches every arm").
- Admit events: VARIABLE reward that DIFFERENTIATES arms — lower
  similarity/novelty thresholds (admit more content) get systematically
  HIGHER judge-like rewards (sampled ~N(mu_arm, 0.7) clipped to 1..5,
  where mu decreases with arm index). This is what "real differentiation"
  looks like: a genuine signal that arm A is better than arm B.
- Compare TWO bandits driven by the SAME admit events:
    MIXED   : admit stream + 110 reject events (the shipped behavior)
    CONTROL : admit stream ONLY (reject-free baseline)
  Any compression of the admit-driven differences in MIXED vs CONTROL is
  attributable to the reject volume.

Reports mean_est per arm for both, and a differentiation metric
(spread = max-min mean_est across the admit-favored arms), on the
full/partial/swamped spectrum.

Run: .venv/bin/python -u scripts/verify_mixed_signal_differentiation.py
"""
import os
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np
from aios.memory.policy import (
    LinUCBBandit, build_context_vector, CONTEXT_DIM, JUDGE_MAX_SCORE,
)

RNG = np.random.default_rng(1234)
REJECT_REWARD = 2.0            # the shipped fixed reject reward
N_REJECTS = 110               # from Subtask 4's observed run
N_ADMIT_EVENTS = 10           # from Subtask 4's observed admit count
# amplify admit events to a plausible multi-trial benchmark volume too,
# so we also see what happens when admits aren't absurdly scarce:
ADMIT_MULTIPLIERS = [1, 5, 20]   # 10, 50, 200 admit events

CTX = build_context_vector("gpt-4o", "profile")
ACTIONS = [0.1, 0.2, 0.3, 0.4, 0.50, 0.59, 0.68, 0.77, 0.86, 0.95]
N_ARMS = len(ACTIONS)

# "True" per-arm admit quality: lower threshold (admits more) => higher
# judge-like reward. Linear from 4.5 (arm 0) down to 2.0 (arm 9), on the
# 1..5 judge scale. This is the differentiation signal we want to detect.
TRUE_MU = np.linspace(4.5, 2.0, N_ARMS)


def _admit_reward(arm):
    r = RNG.normal(TRUE_MU[arm], 0.7)
    return float(np.clip(r, 1.0, 5.0))


def _run(n_admit_events, with_rejects):
    b = LinUCBBandit(actions=ACTIONS, context_dim=CONTEXT_DIM, alpha=1.0)
    # Build the event list. Admit events are distributed across arms
    # (round-robin) so every arm gets a comparable # of admit samples —
    # this isolates "can the variable admit signal differentiate arms"
    # from "which arm the bandit happens to pick".
    admit_events = [(i % N_ARMS, "admit") for i in range(n_admit_events)]
    events = list(admit_events)
    if with_rejects:
        # reject events spread across all arms (reject traffic touches
        # whatever arm was selected; model as uniform across arms).
        reject_events = [(i % N_ARMS, "reject") for i in range(N_REJECTS)]
        events += reject_events
    RNG.shuffle(events)
    for arm, kind in events:
        if kind == "reject":
            b.update(arm, CTX, REJECT_REWARD)
        else:
            b.update(arm, CTX, _admit_reward(arm))
    means = b.arm_mean_estimates(CTX)
    return b, means


def _spread(means):
    return float(np.max(means) - np.min(means))


def _corr_with_truth(means):
    # how well does the learned mean_est ORDER the arms vs TRUE_MU?
    # (Spearman-ish: Pearson on ranks is overkill; use Pearson on values
    # normalized — we mainly care about monotonic separation.)
    tm = TRUE_MU / JUDGE_MAX_SCORE
    if np.std(means) < 1e-9:
        return 0.0
    return float(np.corrcoef(means, tm)[0, 1])


def main():
    print("=" * 70)
    print("MIXED-SIGNAL DIFFERENTIATION PROBE — Subtask 5")
    print("=" * 70)
    print(f"reject reward = {REJECT_REWARD} (fixed, normalized "
          f"{REJECT_REWARD/JUDGE_MAX_SCORE:.2f}); {N_REJECTS} reject events")
    print(f"admit reward = variable N(mu_arm, 0.7) clip[1,5], "
          f"mu decreasing arm0->arm9 = {TRUE_MU[0]:.1f}->{TRUE_MU[-1]:.1f} "
          f"(normalized {TRUE_MU[0]/5:.2f}->{TRUE_MU[-1]/5:.2f})")
    print(f"TRUE arm ordering: arm0 best, arm9 worst (lower thr = better)\n")

    for mult in ADMIT_MULTIPLIERS:
        n_admit = N_ADMIT_EVENTS * mult
        _, mix = _run(n_admit, with_rejects=True)
        _, ctl = _run(n_admit, with_rejects=False)
        ratio = n_admit / N_REJECTS
        print(f"--- admit events = {n_admit}  (admit:reject = "
              f"{ratio:.2f}:1) ---")
        print(f"  arm | thr  | CONTROL mean_est | MIXED mean_est | Δ")
        for a in range(N_ARMS):
            d = mix[a] - ctl[a]
            print(f"  {a:3d} | {ACTIONS[a]:.2f} | {ctl[a]:15.4f} | "
                  f"{mix[a]:13.4f} | {d:+.4f}")
        cs, ms = _spread(ctl), _spread(mix)
        cc, mc = _corr_with_truth(ctl), _corr_with_truth(mix)
        print(f"  spread(max-min mean_est): CONTROL={cs:.4f}  MIXED={ms:.4f}"
              f"  (compression: {(1-ms/cs)*100 if cs>1e-9 else 0:.0f}%)")
        print(f"  corr(mean_est, TRUE quality): CONTROL={cc:+.3f}  "
              f"MIXED={mc:+.3f}")
        # verdict for this ratio
        if ms >= 0.6 * cs and mc >= 0.7:
            v = "FULL/NEAR-FULL differentiation preserved"
        elif ms >= 0.15 * cs and mc >= 0.4:
            v = "PARTIAL (differentiation compressed but present/ordered)"
        else:
            v = "SWAMPED (differences flattened / ordering lost)"
        print(f"  -> {v}\n")


if __name__ == "__main__":
    main()

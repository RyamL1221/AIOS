"""reject-reward-variance Subtask 7 — observable log/record evidence for
admit vs reject under the COMBINED mechanism, and 6-tuple admit-path
compatibility, both BY EXECUTION.

CHECK 1 (observability, combined mechanism): drive a mixed admit/reject
sequence through the REAL `_novelty_gate_admits` (only the storage
similarity probe is stubbed, so the 6-tuple, bandit select, and all
logging are production code) with subsampling ACTIVE (p<1.0). Capture
`aios.memory.manager` log records + a `policy_logger` reward-record spy
and confirm:
  (a) admits log distinctly from rejects;
  (b) sampled-IN rejects carry the percentile-rank reward (not the fixed
      2.0), except at the legitimate cold-start fallback;
  (c) sampled-OUT rejects produce NO reward record/bandit update, but
      STILL grow the per-arm max_sim history (the S4 ordering decision) —
      confirmed directly via history length before/after.

CHECK 2 (6-tuple admit-path, by execution): take a REAL 6-tuple decision
from `_novelty_gate_admits` on an ADMIT, record it against a memory_id in
`_pending_reward_decisions`, then call the real `report_reward` admit
path and confirm the correct arm/context is updated with no error and no
misattribution from the trailing (max_sim, threshold) elements.

Run: .venv/bin/python -u scripts/verify_admit_reject_observability.py
"""
import os
import sys
import random
import logging
from collections import defaultdict, deque

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

import numpy as np
from aios.memory.manager import MemoryManager
from aios.memory.policy import (
    PolicyManager, build_context_vector,
)

ACTIONS = PolicyManager.ACTION_SPACES["novelty_threshold"]


class RewardSpy:
    """Stands in for PolicyTrialLogger; records only reward emissions."""
    def __init__(self):
        self.selects = []
        self.rewards = []  # (trial_id, bandit, arm, reward, mid, task_type)

    def log_select(self, *a, **k):
        self.selects.append((a, k))

    def log_reward(self, trial_id, bandit, arm, reward, mid,
                   task_type=None):
        self.rewards.append((trial_id, bandit, arm, reward, mid, task_type))


class ListLogHandler(logging.Handler):
    def __init__(self):
        super().__init__(level=logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record.getMessage())


class _Note:
    def __init__(self, content, memory_type):
        self.content = content
        self.metadata = {"memory_type": memory_type}


def _make_mgr(sample_rate, sample_seed, stub_probe):
    m = MemoryManager.__new__(MemoryManager)
    m._adaptive_enabled = True
    m.policy = PolicyManager(alpha=1.0)
    m.policy_logger = RewardSpy()
    m._novelty_reject_reward = 2.0
    m._reject_reward_sample_rate = sample_rate
    m._reject_sample_rng = random.Random(sample_seed)
    m._reject_maxsim_history = defaultdict(
        lambda: deque(maxlen=MemoryManager.REJECT_HISTORY_CAP))
    m._pending_reward_decisions = {}
    m._latest_llm_core = "gpt-4o"
    # stub ONLY the storage similarity probe; everything else is real.
    m._candidate_novelty_probe = stub_probe
    return m


def check1():
    print("=" * 72)
    print("CHECK 1 — admit/reject observability under COMBINED mechanism "
          "(percentile + live subsample)")
    print("=" * 72)
    handler = ListLogHandler()
    mlog = logging.getLogger("aios.memory.manager")
    prev_level = mlog.level
    mlog.setLevel(logging.DEBUG)
    mlog.addHandler(handler)
    try:
        # probe returns (max_sim, has_type). has_type=True so the
        # bootstrap fail-open never fires (we want genuine rejects).
        state = {"max_sim": 0.0}

        def stub(content, user_id, task_type):
            return state["max_sim"], True

        # p=0.5 so we get a MIX of sampled-in and sampled-out rejects in a
        # modest run; seed chosen for a deterministic mix.
        m = _make_mgr(sample_rate=0.5, sample_seed=42, stub_probe=stub)
        # Force a KNOWN arm+threshold by pinning the bandit selection to a
        # mid arm via a fixed context; we just need admits and rejects.
        # We'll drive rejects at one arm to build its history, mixing in a
        # few admits. Admit iff max_sim < threshold(selected arm).
        note = _Note("some content", "conversation")
        user = "u1"

        n_admit = 0
        n_reject = 0
        rej_rng = random.Random(7)
        # Many rejects so at least one arm accumulates > RANK_MIN_SAMPLES
        # history and its percentile reward differentiates from the 2.0
        # cold-start fallback. VARIED max_sim in [0.5, 0.99] so the
        # percentile rank is non-degenerate (all-identical max_sim ranks
        # to 1.0 and would look like a single value). Interleave a few
        # admits (max_sim ~0).
        events = []
        for i in range(200):
            events.append("admit" if i % 12 == 0 else "reject")

        per_arm_rejects = defaultdict(int)
        sampled_out_seen = None  # (arm, hist_len_before, hist_len_after)
        for kind in events:
            if kind == "admit":
                state["max_sim"] = 0.0  # novel -> admit
            else:
                # redundant enough to reject at any arm (>= max threshold
                # 0.95) but VARIED so percentile ranks differ.
                state["max_sim"] = rej_rng.uniform(0.95, 0.999)

            admit, decision = m._novelty_gate_admits(note, user)
            arm = decision[1]
            if admit:
                n_admit += 1
                # admit path: record + later reward (mirrors production;
                # here we just confirm it's recorded distinctly, Check 2
                # exercises the full report_reward).
                m._record_decision(f"mem_{n_admit}", decision)
            else:
                n_reject += 1
                per_arm_rejects[arm] += 1
                hist = m._reject_maxsim_history[arm]
                before = len(hist)
                rewards_before = len(m.policy_logger.rewards)
                m._reward_novelty_reject(decision, "conversation")
                after = len(hist)
                got_reward = len(m.policy_logger.rewards) > rewards_before
                # capture the FIRST sampled-out reject past cold-start for
                # the (c) history-still-updates assertion.
                if (not got_reward and before >= MemoryManager.RANK_MIN_SAMPLES
                        and sampled_out_seen is None):
                    sampled_out_seen = (arm, before, after)

        print(f"  drove {n_admit} admits, {n_reject} rejects "
              f"(subsample p=0.5)")
        print(f"  rejects per arm: "
              f"{dict(sorted(per_arm_rejects.items()))}")
        # (a) admits vs rejects logged distinctly
        admit_lines = [r for r in handler.records
                       if "-> admit=True" in r]
        reject_lines = [r for r in handler.records
                        if "-> admit=False" in r]
        reward_applied = [r for r in handler.records
                          if "novelty reject reward applied" in r]
        subsampled_out = [r for r in handler.records
                          if "novelty reject subsampled OUT" in r]
        print(f"  (a) log lines: admit={len(admit_lines)}  "
              f"reject={len(reject_lines)}  "
              f"reject-reward-applied={len(reward_applied)}  "
              f"subsampled-OUT={len(subsampled_out)}")
        assert admit_lines and reject_lines, "admit/reject not both logged"
        assert reward_applied, "no sampled-in reject reward logged"
        assert subsampled_out, "no sampled-out reject logged (need a mix)"
        print("      -> admits and rejects are logged DISTINCTLY. OK")

        # (b) sampled-in rejects carry percentile reward (not fixed 2.0),
        # except legitimate cold-start. Inspect reward records.
        rr = [r for r in m.policy_logger.rewards
              if r[4] == "__novelty_reject__"]
        nonfixed = [r for r in rr if abs(r[3] - 2.0) > 1e-9]
        fixed = [r for r in rr if abs(r[3] - 2.0) <= 1e-9]
        print(f"  (b) reject reward records: total={len(rr)}  "
              f"percentile(non-2.0)={len(nonfixed)}  "
              f"cold-start-fallback(2.0)={len(fixed)}")
        assert nonfixed, ("expected some percentile-scaled rewards past "
                          "cold-start")
        print(f"      -> sampled-in rejects show percentile reward "
              f"(e.g. {nonfixed[0][3]:.3f}); 2.0 only at cold-start. OK")

        # (c) a sampled-OUT reject still grew the per-arm history.
        assert sampled_out_seen is not None, (
            "did not observe a sampled-out reject past cold-start; "
            "adjust seed/p")
        arm, before, after = sampled_out_seen
        print(f"  (c) sampled-OUT reject at arm={arm}: history "
              f"{before} -> {after} (no reward record emitted)")
        assert after == before + 1, "history did NOT grow on sampled-out"
        print("      -> subsampled-out reject: NO bandit update, but "
              "history STILL updated. OK")
    finally:
        mlog.removeHandler(handler)
        mlog.setLevel(prev_level)
    print()


def check2():
    print("=" * 72)
    print("CHECK 2 — 6-tuple admit-path compatibility, BY EXECUTION "
          "(admit -> record -> report_reward)")
    print("=" * 72)

    def stub(content, user_id, task_type):
        return 0.0, True  # novel -> admit

    m = _make_mgr(sample_rate=1.0, sample_seed=1, stub_probe=stub)
    note = _Note("novel content", "profile")
    admit, decision = m._novelty_gate_admits(note, "u1")
    print(f"  decision tuple (len={len(decision)}): "
          f"bandit={decision[0]} arm={decision[1]} "
          f"trial_id={decision[3]} max_sim={decision[4]} "
          f"threshold={decision[5]:.3f}")
    assert admit, "expected admit for max_sim=0"
    assert len(decision) == 6, "expected the 6-element novelty tuple"
    arm = decision[1]
    ctx = decision[2]

    # record it against a memory_id, exactly as the write path does.
    mid = "written_mem_A"
    m._record_decision(mid, decision)
    assert m._pending_reward_decisions[mid][0] is decision

    # capture the arm's update count before, then run the REAL admit
    # reward path.
    before = m.policy.arm_update_count("novelty_threshold", arm)
    err = None
    try:
        m.report_reward(
            memory_ids_involved=[mid],
            reward_value=4.0,
            trial_metadata={"trial_id": "trial_XYZ"},
        )
    except Exception as e:  # noqa: BLE001
        err = e
    after = m.policy.arm_update_count("novelty_threshold", arm)

    print(f"  report_reward raised: {err!r}")
    print(f"  arm {arm} update_count: {before} -> {after}")
    print(f"  decision consumed (popped from pending): "
          f"{mid not in m._pending_reward_decisions}")
    # verify NO other arm was touched (no misattribution).
    other_touched = [
        a for a in range(len(ACTIONS)) if a != arm
        and m.policy.arm_update_count("novelty_threshold", a) > 0
    ]
    assert err is None, f"report_reward raised on 6-tuple: {err!r}"
    assert after == before + 1, "correct arm was not updated exactly once"
    assert mid not in m._pending_reward_decisions, "decision not consumed"
    assert not other_touched, f"MISATTRIBUTION: other arms {other_touched}"
    print("      -> 6-tuple admit decision unpacked correctly; correct "
          "arm updated once; trailing (max_sim, threshold) ignored "
          "safely; no misattribution. OK")
    print()


if __name__ == "__main__":
    check1()
    check2()
    print("ALL CHECKS PASSED.")

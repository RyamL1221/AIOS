"""New project Subtask 4 — verify reject-reward fix AT SCALE + check for
reject-reward frequency dominance.

Extends the Subtask 1 quantify pattern to a much larger volume so
arm-level statistics are meaningful (not small-N noise). In-process,
real MemoryManager + real InHouseProvider, adaptive policy ON.

Answers by execution:
 (1) reward-update volume vs the ~3-per-150-trials baseline (rejects are
     now reward-eligible inline);
 (2) per-source (memory_type) rejects/admits/reward-updates breakdown;
 (3) frequency-dominance: does the reject reward's high frequency +
     ZERO variance (fixed 2.0) make reject-heavy novelty arms look
     artificially over-confident vs admit-heavy arms?

Run: .venv/bin/python -u scripts/verify_reject_reward_at_scale.py
"""
import logging
import os
import sys
import time
from collections import Counter, defaultdict

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

logging.disable(logging.CRITICAL)

import numpy as np
from aios.config.config_manager import config as global_config
from aios.memory.manager import MemoryManager
from aios.memory.conversation_extractor import ConversationExtractor
from aios.syscall.memory import MemorySyscall
from cerebrum.memory.apis import MemoryQuery


def _build():
    mem = dict(global_config.config.get("memory", {}))
    mem["provider"] = "in-house"
    mem["adaptive_policy"] = {"enabled": True, "alpha": 1.0}
    mem.pop("static_thresholds", None)
    mem["auto_extract"] = True
    global_config.config["memory"] = mem
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto
    return MemoryManager(log_mode="console")


# DENSE corpus: few topics, many near-duplicate variations, so after the
# first-of-type bootstrap admit, most similar follow-ups are REJECTED —
# this is what stresses the reject-reward path at volume (a varied corpus
# admits almost everything and never exercises rejects).
TOPICS = ["weather API", "auth service"]  # deliberately few -> dense
PHRASINGS = [
    "the {t} needs work", "focus on the {t}", "improve the {t}",
    "the {t} is important", "prioritize the {t}", "the {t} matters",
]


def _explicit_content(i):
    t = TOPICS[i % len(TOPICS)]
    p = PHRASINGS[i % len(PHRASINGS)]
    mtype = "profile" if i % 2 == 0 else "task_context"
    return f'{{"note": "{p.format(t=t)}"}}', mtype


def _conv_content(i):
    t = TOPICS[i % len(TOPICS)]
    p = PHRASINGS[i % len(PHRASINGS)]
    return (f"Question about {t}?", p.format(t=t))


def main():
    mgr = _build()
    user = f"scale_{int(time.time())}"

    # per-source tallies
    submitted = Counter()
    rejected = Counter()
    admitted = Counter()

    # Spy on policy.update directly (always present, unlike policy_logger
    # which is None when trial_log is unconfigured). Every reject-reward
    # is a novelty update with reward == the configured reject value; we
    # also tag it with the source we're about to reject (set just before
    # the address_request call in addr_wrap).
    reject_updates = []          # (arm_index, reward, source)
    all_novelty_updates = []     # (arm_index, reward)
    orig_update = mgr.policy.update
    _pending_source = {"mtype": None}

    def update_spy(bandit, arm, ctx, reward, _o=orig_update):
        if bandit == "novelty_threshold":
            all_novelty_updates.append((arm, reward))
            if abs(reward - mgr._novelty_reject_reward) < 1e-9:
                reject_updates.append((arm, reward, _pending_source["mtype"]))
        return _o(bandit, arm, ctx, reward)
    mgr.policy.update = update_spy

    # wrap address_request to tally add outcomes by memory_type
    orig_addr = mgr.address_request

    def addr_wrap(sc, _o=orig_addr):
        q = sc.query
        is_add = getattr(q, "operation_type", None) == "add_memory"
        mtype = None
        if is_add:
            mtype = ((q.params or {}).get("metadata") or {}).get(
                "memory_type", "?")
            submitted[mtype] += 1
            _pending_source["mtype"] = mtype  # for the update_spy tag
        r = _o(sc)
        if is_add:
            if getattr(r, "memory_id", None) is None \
                    and getattr(r, "success", None) is True:
                rejected[mtype] += 1
            elif getattr(r, "memory_id", None) is not None:
                admitted[mtype] += 1
        return r
    mgr.address_request = addr_wrap

    N = 60  # per source family -> ~180 total writes, dozens of decisions
    ext = ConversationExtractor(mgr, {"auto_extract": True})

    # explicit writes
    for i in range(N):
        c, mt = _explicit_content(i)
        q = MemoryQuery(operation_type="add_memory", params={
            "content": c, "context": mt, "category": mt,
            "metadata": {"user_id": user, "owner_agent": "agent",
                         "memory_type": mt, "sharing_policy": "shared"}})
        mgr.address_request(MemorySyscall("agent", q))

    # auto-extracted writes
    for i in range(N):
        u, a = _conv_content(i)
        ext._store_conversation("assistant_agent", u, a, user_id=user)

    # --- reporting ---
    nb = mgr.policy._bandits["novelty_threshold"]
    total_sub = sum(submitted.values())
    total_rej = sum(rejected.values())
    total_adm = sum(admitted.values())
    total_updates = nb.update_count  # every novelty bandit update
    reject_reward_count = len(reject_updates)

    print("=" * 66)
    print("REJECT-REWARD AT SCALE — Subtask 4")
    print("=" * 66)
    print(f"user: {user}")
    print(f"\n(1) VOLUME")
    print(f"  total writes submitted: {total_sub}")
    print(f"  rejected: {total_rej}   admitted: {total_adm}")
    print(f"  novelty bandit TOTAL reward-updates: {total_updates}")
    print(f"    of which reject-reward updates: {reject_reward_count}")
    print(f"  original baseline was ~3 reward-updates per 150 trials.")
    print(f"  -> this run: {total_updates} updates from {total_sub} writes "
          f"= {total_updates/max(total_sub,1)*100:.0f}% of writes yield a "
          f"novelty update (vs ~3/(writes in 150 trials) before).")

    print(f"\n(2) PER-SOURCE breakdown (memory_type)")
    rr_by_src = Counter(src for _, _, src in reject_updates)
    for src in sorted(submitted):
        s, rj, ad = submitted[src], rejected[src], admitted[src]
        rr = rr_by_src.get(src, 0)
        print(f"  {src:14s}: submitted={s:3d} rejected={rj:3d} "
              f"admitted={ad:3d} reject-reward-updates={rr:3d} "
              f"(reject rate {rj/max(s,1)*100:.0f}%)")
    print(f"  NOTE: reject rate asymmetry across sources is EXPECTED and "
          f"deferred (global, not per-source reward). The check here is "
          f"whether each source now RECEIVES reward signal proportional "
          f"to its (mostly-reject) volume, vs the original 1-rewarded-"
          f"admit-total picture.")

    print(f"\n(3) FREQUENCY-DOMINANCE check (novelty bandit arm state)")
    # arm update counts + mean estimate (exploitation term) per arm.
    # Use a neutral context to read theta·x per arm.
    ctx = None
    # reconstruct a representative context (profile task_type)
    from aios.memory.policy import build_context_vector
    ctx = build_context_vector("gpt-4o", "profile")
    means = nb.arm_mean_estimates(ctx)
    scores = nb.arm_scores(ctx)
    actions = nb.actions
    print(f"  arm | thr  | updates | mean_est(theta.x) | ucb_score | bonus")
    for a in range(nb.n_arms):
        uc = nb.arm_update_count(a)
        bonus = scores[a] - means[a]
        print(f"  {a:3d} | {actions[a]:.2f} | {uc:7d} | "
              f"{means[a]:16.4f} | {scores[a]:8.4f} | {bonus:.4f}")
    updated_arms = [a for a in range(nb.n_arms)
                    if nb.arm_update_count(a) > 0]
    print(f"\n  arms that received ANY update: {updated_arms}")
    print(f"  reject reward is FIXED 2.0 (zero variance) and HIGH "
          f"frequency ({reject_reward_count} of {total_updates} updates).")

    # Interpretation aid: are all/most updates concentrated on few arms,
    # and are those the arms selected during the mostly-reject run?
    conc = Counter()
    for a in range(nb.n_arms):
        conc[a] = nb.arm_update_count(a)
    top = conc.most_common(3)
    print(f"  update concentration (top arms): {top}")

    print("\n" + "=" * 66)
    print("See design doc for interpretation of (3).")


if __name__ == "__main__":
    main()

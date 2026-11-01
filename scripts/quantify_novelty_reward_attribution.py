"""New project, Subtask 1 — quantify novelty-gate reward attribution
baseline AFTER the routing project (ConversationExtractor now routes
through the novelty gate too, Subtask 8).

In-process, real MemoryManager + real InHouseProvider (embedding-based;
no kernel server / Ollama), same pattern as the routing project's
verify_* scripts. INVESTIGATION ONLY — no fix.

Produces BOTH write types at volume:
  - benchmark-explicit writes: ProfileAgent/TaskAgent-style create_memory
    (memory_type="profile"/"task_context")
  - auto-extracted writes: ConversationExtractor._store_conversation
    (memory_type="conversation"), routed via address_request (Subtask 8)

Then a retrieve+reward loop (the only way an admitted novelty decision,
keyed by its written memory_id, can earn a reward: the memory must be
retrieved and its trial rewarded). Cross-references:
  - total novelty admits (via _record_decision), broken out by write
    source using the note's memory_type (the provenance signal the
    select-log carries as task_type);
  - of those admits, how many memory_ids ever received a reward.

Evidence: an in-memory spy on _record_decision (admits + their source)
and on policy.update / report_reward (rewards). Also cross-checks the
reject-path return contract.

Run: .venv/bin/python scripts/quantify_novelty_reward_attribution.py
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


def _ck(msg):
    print(f"[ck] {msg}", flush=True)


logging.disable(logging.CRITICAL)  # quiet; we use spies, not log parsing
_ck("imports starting")

from aios.config.config_manager import config as global_config
from aios.memory.manager import MemoryManager
from aios.memory.conversation_extractor import ConversationExtractor
from aios.syscall.memory import MemorySyscall
from cerebrum.memory.apis import MemoryQuery, MemoryResponse
from cerebrum.llm.apis import LLMQuery


def _build_adaptive():
    mem = dict(global_config.config.get("memory", {}))
    mem["provider"] = "in-house"
    mem["adaptive_policy"] = {"enabled": True, "alpha": 1.0}
    mem.pop("static_thresholds", None)
    mem["auto_inject"] = True
    mem["auto_extract"] = True
    mem["relevance_threshold"] = 0.0
    mem["max_injected_memories"] = 50
    mem["max_memory_tokens"] = 100000
    global_config.config["memory"] = mem
    sto = dict(global_config.config.get("storage", {}))
    sto["vector_db_backend"] = "chroma"
    global_config.config["storage"] = sto
    return MemoryManager(log_mode="console")


# ---- content ----
PROFILE_WRITES = [
    ('{"name": "Alex", "prefers": "Python"}', "profile"),
    ('{"name": "Alex", "team": "platform"}', "profile"),
]
TASK_WRITES = [
    ('{"task": "build weather API", "stack": "FastAPI"}', "task_context"),
    ('{"task": "add caching", "target": "endpoints"}', "task_context"),
    ('{"task": "deploy to AWS", "mode": "autoscale"}', "task_context"),
]
CONV_TURNS = [
    ("What should I focus on?", "Focus on caching for the weather API."),
    ("How to improve perf?", "Add rate limiting and caching."),
    ("Deployment advice?", "Deploy to AWS with autoscaling."),
    ("Any monitoring tips?", "Add observability to the API."),
    ("What about GraphQL?", "Consider GraphQL vs REST tradeoffs."),
    ("Caching strategy?", "Use Redis for the weather forecast cache."),
]
QUERIES = ["weather API focus", "performance", "deployment", "caching"] * 3


def main():
    _ck("main: building manager")
    mgr = _build_adaptive()
    _ck("main: manager built")
    user = f"attr_{int(time.time())}"

    # --- spies ---
    # admits: memory_id -> memory_type (write-source provenance).
    admit_source: dict[str, str] = {}
    orig_record = mgr._record_decision

    def record_spy(memory_id, decision, _o=orig_record):
        # decision = (bandit, arm, ctx, trial_id). Only novelty decisions
        # are keyed by a REAL written memory_id at add time; the injector
        # retrieve decisions are keyed by __injector__{tid}. We tag the
        # source when we know it (set just before the add call below).
        if decision[0] == "novelty_threshold":
            admit_source[memory_id] = record_spy.current_type
        return _o(memory_id, decision)
    record_spy.current_type = "unknown"
    mgr._record_decision = record_spy

    # rewards actually applied, by memory_id
    rewarded_ids: Counter = Counter()
    orig_update = mgr.policy.update

    def update_spy(bandit, arm, ctx, reward, _o=orig_update):
        return _o(bandit, arm, ctx, reward)
    mgr.policy.update = update_spy

    reject_contract_samples = []

    submitted_by_source = Counter()
    rejected_by_source = Counter()

    # Wrap address_request to tally ALL add_memory outcomes by
    # memory_type uniformly (covers both explicit adds AND the
    # ConversationExtractor's internally-built add_query, which we don't
    # otherwise see the return of).
    orig_addr = mgr.address_request

    def addr_wrap(syscall, _o=orig_addr):
        q = syscall.query
        is_add = getattr(q, "operation_type", None) == "add_memory"
        mtype = None
        if is_add:
            mtype = ((q.params or {}).get("metadata") or {}).get(
                "memory_type", "unknown")
            submitted_by_source[mtype] += 1
        r = _o(syscall)
        if is_add and getattr(r, "memory_id", None) is None \
                and getattr(r, "success", None) is True:
            rejected_by_source[mtype] += 1
            reject_contract_samples.append(
                (getattr(r, "success", None), getattr(r, "memory_id", None)))
        return r
    mgr.address_request = addr_wrap

    def _explicit_add(content, mtype, agent):
        record_spy.current_type = mtype
        q = MemoryQuery(operation_type="add_memory", params={
            "content": content, "context": mtype, "category": mtype,
            "metadata": {"user_id": user, "owner_agent": agent,
                         "memory_type": mtype, "sharing_policy": "shared"}})
        return mgr.address_request(MemorySyscall(agent, q))

    # --- 1. explicit writes (profile + task) ---
    for c, t in PROFILE_WRITES:
        _explicit_add(c, t, "profile_agent")
    for c, t in TASK_WRITES:
        _explicit_add(c, t, "task_agent")

    # --- 2. auto-extracted writes via ConversationExtractor ---
    ext = ConversationExtractor(mgr, {"auto_extract": True})
    record_spy.current_type = "conversation"
    for u, a in CONV_TURNS:
        # _store_conversation builds its own add_query (memory_type=
        # "conversation") and routes through address_request.
        ext._store_conversation("assistant_agent", u, a, user_id=user)

    # snapshot admits so far (before retrieve/reward loop, which only
    # records injector RETRIEVE decisions, not novelty)
    total_admits = len(admit_source)
    by_source = Counter(admit_source.values())

    # --- 3. retrieve + reward loop: the ONLY way an admitted novelty
    # memory_id earns a reward is to be retrieved and its trial rewarded.
    # report_reward credits memory_ids in memory_ids_involved. We feed
    # each retrieval's surviving memory_ids as involved.
    from aios.memory.context_injector import ContextInjector
    inj = ContextInjector(mgr, {"auto_inject": True,
                                "relevance_threshold": 0.0,
                                "max_injected_memories": 50,
                                "max_memory_tokens": 100000})
    novelty_rewarded_ids = set()
    for i, qt in enumerate(QUERIES):
        # retrieve directly to learn which memory_ids survive, then
        # report_reward crediting those ids (mirrors how the harness
        # would credit the injected set).
        rq = MemoryQuery(operation_type="retrieve_memory", params={
            "content": qt, "k": 50, "user_id": user,
            "agent_name": "assistant_agent"})
        resp = mgr.address_request(MemorySyscall("assistant_agent", rq))
        ids = [r.get("memory_id") for r in (resp.search_results or [])
               if r.get("memory_id")]
        # credit these memory_ids (novelty decisions keyed by memory_id
        # live in _pending_reward_decisions until popped here)
        before = {k: list(v) for k, v in
                  mgr._pending_reward_decisions.items()}
        mgr.report_reward(ids, 4.0, {"trial_id": str(i)})
        # any novelty decision whose memory_id was in `ids` got popped+
        # rewarded this call
        for mid in ids:
            if mid in admit_source and mid in before:
                if any(d[0] == "novelty_threshold" for d in before[mid]):
                    novelty_rewarded_ids.add(mid)

    # --- report ---
    print("=" * 64)
    print("NOVELTY-GATE REWARD ATTRIBUTION BASELINE (post-routing)")
    print("=" * 64)
    print(f"user_id: {user}")
    print(f"\nWrites submitted: explicit={len(PROFILE_WRITES)+len(TASK_WRITES)} "
          f"(profile={len(PROFILE_WRITES)}, task={len(TASK_WRITES)}), "
          f"auto-extract={len(CONV_TURNS)}")
    print(f"  submitted by source: {dict(submitted_by_source)}")
    print(f"  REJECTED by novelty gate, by source: "
          f"{dict(rejected_by_source)} "
          f"(total rejected={sum(rejected_by_source.values())})")
    print(f"\nNovelty ADMITS (via _record_decision), total={total_admits}")
    print(f"  by write source (memory_type): {dict(by_source)}")
    print(f"    - explicit (profile+task_context): "
          f"{by_source.get('profile',0)+by_source.get('task_context',0)}")
    print(f"    - auto-extract (conversation): "
          f"{by_source.get('conversation',0)}")

    n_rew = len(novelty_rewarded_ids)
    frac = (n_rew / total_admits * 100) if total_admits else 0.0
    rew_by_src = Counter(admit_source[m] for m in novelty_rewarded_ids)
    print(f"\nNovelty admits that EVER received a reward: {n_rew}/"
          f"{total_admits} = {frac:.1f}%")
    print(f"  rewarded by source: {dict(rew_by_src)}")
    print(f"\nComparison to ORIGINAL baseline (26 admits / 3 rewarded "
          f"= 11.5%):")
    print(f"  this run: {n_rew}/{total_admits} = {frac:.1f}%")

    # reject-path contract
    print(f"\nREJECT-PATH CONTRACT re-confirmation:")
    if reject_contract_samples:
        uniq = set(reject_contract_samples)
        print(f"  observed reject returns (success, memory_id): {uniq}")
        all_ok = all(s is True and m is None
                     for s, m in reject_contract_samples)
        print(f"  all rejects are (success=True, memory_id=None) => "
              f"nothing to attribute reward to: {all_ok}")
    else:
        print("  no rejects observed in this run (all writes admitted); "
              "reject contract not exercised here — see note.")

    print("\nNOTE: 'rewarded' here means the memory_id was popped+credited "
          "by report_reward at least once. Whether that reflects the real "
          "harness's reward rate depends on how often each written memory "
          "is later retrieved+injected; this in-process loop credits every "
          "surviving retrieved id, so it is an UPPER bound on attribution, "
          "not the harness's actual rate.")


if __name__ == "__main__":
    main()

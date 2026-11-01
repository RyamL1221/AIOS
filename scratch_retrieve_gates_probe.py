"""
Diagnostic scratch script — Subtask 2: measure the retrieve-time gates
(similarity_threshold, redundancy_threshold) on real accumulated data.

Real MemoryManager + real Mem0Provider, in-process, real config.yaml
(provider=mem0, adaptive_policy.enabled=true). No mocking.

What it does:
  1. Accumulate several genuinely-varied session-style memories under
     one fresh user_id.
  2. Run MULTIPLE retrievals through provider.retrieve_memory and log
     the `similarity` field on every entry (expect None per the trace).
  3. Run the real Gate 1 (_filter_by_similarity) and confirm fail-open
     pass-through regardless of content.
  4. Compute the REAL _pairwise_cosine values Gate 2
     (_dedupe_by_redundancy) uses, across distinct AND near-duplicate
     content, and report actual numbers vs the 0.70 redundancy floor.
  5. Sanity check: call the Mem0 provider's underlying client.search()
     directly (bypassing the get_all-based retrieve_memory wrapper) to
     confirm search() returns usable, differentiated similarity scores.

NOT permanent code. Delete after the investigation.

Usage:
    .venv/bin/python scratch_retrieve_gates_probe.py
"""
import uuid

from cerebrum.memory.apis import MemoryQuery

from aios.memory.manager import MemoryManager
from aios.syscall.memory import MemorySyscall


def make_syscall(agent_name, query):
    sc = MemorySyscall(agent_name, query)
    sc.barrier_seq = 0
    sc.barrier_snapshot = 0
    return sc


def add(manager, content, user_id, memory_type, owner):
    q = MemoryQuery(
        operation_type="add_memory",
        params={
            "content": content,
            "metadata": {
                "user_id": user_id,
                "memory_type": memory_type,
                "owner_agent": owner,
                "sharing_policy": "shared",
            },
        },
    )
    return manager.address_request(make_syscall(owner, q))


# Genuinely varied session content + a couple deliberately near-dup
# conversation turns so we can see whether pairwise cosine EVER crosses
# 0.70 for real near-duplicates.
WRITES = [
    ('{"name": "Alex Chen", "role": "backend engineer", '
     '"location": "Seattle", "prefers": "Python and Go"}',
     "profile", "profile_agent"),
    ('{"current_project": "billing service gRPC migration", '
     '"deadline": "Q3", "priority": "high"}',
     "task_context", "task_agent"),
    ("User asked how to configure TLS certificates for the "
     "internal load balancer on port 8443.",
     "conversation", "assistant_agent"),
    ("User wants the best pandas method to pivot a dataframe of "
     "quarterly sales figures by region.",
     "conversation", "assistant_agent"),
    ("User is debugging a race condition in a Rust tokio task "
     "under high concurrency load.",
     "conversation", "assistant_agent"),
    ("User asked for a vector database recommendation for a RAG "
     "pipeline over 50 million document chunks.",
     "conversation", "assistant_agent"),
    # deliberate near-duplicate of the TLS turn above:
    ("User asked how to set up TLS certificates for the internal "
     "load balancer on port 8443.",
     "conversation", "assistant_agent"),
]

# Queries to drive multiple retrievals.
QUERIES = [
    "How do I configure TLS certificates?",
    "What is the user's current project?",
    "pandas dataframe pivot by region",
    "Tell me about the user.",
]


def main():
    manager = MemoryManager(provider="mem0")
    print(f"adaptive_enabled = {manager._adaptive_enabled}")
    print(f"static_enabled   = "
          f"{getattr(manager, '_static_thresholds_enabled', '?')}")

    user_id = f"gate_probe_{uuid.uuid4().hex[:8]}"
    print(f"user_id = {user_id}\n")

    print("--- Accumulating memories ---")
    for c, mt, owner in WRITES:
        r = add(manager, c, user_id, mt, owner)
        print(f"  add [{mt:<13}] success={getattr(r,'success','?')} "
              f"id={str(getattr(r,'memory_id',None))[:8]}")

    # ---------------------------------------------------------------
    # Step 2+3: retrieve_memory similarity field + Gate 1 fail-open
    # ---------------------------------------------------------------
    print("\n" + "=" * 68)
    print("STEP 2/3: similarity field per entry + Gate 1 fail-open")
    print("=" * 68)
    for qi, qtext in enumerate(QUERIES, 1):
        probe = MemoryQuery(
            operation_type="retrieve_memory",
            params={"content": qtext, "k": 10, "user_id": user_id},
        )
        resp = manager.provider.retrieve_memory(probe)
        results = getattr(resp, "search_results", []) or []
        sims = [r.get("similarity") for r in results]
        n_none = sum(1 for s in sims if s is None)
        print(f"\n  Q{qi}: {qtext!r}")
        print(f"    returned {len(results)} entries; "
              f"similarity values = {sims}")
        print(f"    None count = {n_none}/{len(results)}")

        # Real Gate 1 on real results, across a range of thresholds.
        for thr in (0.20, 0.50, 0.70):
            kept = MemoryManager._filter_by_similarity(results, thr)
            print(f"    Gate1 _filter_by_similarity(thr={thr:.2f}) "
                  f"-> kept {len(kept)}/{len(results)}")

    # ---------------------------------------------------------------
    # Step 4: real _pairwise_cosine values for Gate 2
    # ---------------------------------------------------------------
    print("\n" + "=" * 68)
    print("STEP 4: real _pairwise_cosine values (redundancy Gate 2)")
    print("=" * 68)
    contents = [c for c, _, _ in WRITES]
    labels = [f"{i}:{mt}" for i, (_, mt, _) in enumerate(WRITES)]
    print("  Pairwise cosine across all accumulated content:")
    max_pair = (None, -1.0)
    for i in range(len(contents)):
        for j in range(i + 1, len(contents)):
            cos = MemoryManager._pairwise_cosine(
                contents[i], contents[j]
            )
            flag = "  <-- >0.70" if cos > 0.70 else ""
            if cos > max_pair[1]:
                max_pair = ((i, j), cos)
            # Only print the higher pairs + the near-dup pair to keep
            # output readable, plus always the (2,6) TLS near-dup.
            near_dup = {i, j} == {2, 6}
            if cos >= 0.30 or near_dup:
                tag = "  [NEAR-DUP PAIR]" if near_dup else ""
                print(f"    {labels[i]:<16} vs {labels[j]:<16} "
                      f"cos={cos:.4f}{flag}{tag}")
    print(f"\n  MAX pair overall: {max_pair}")

    # Run the real dedupe at the config's redundancy floor (0.70).
    fake_results = [{"content": c} for c in contents]
    for thr in (0.70, 0.85, 0.45):
        deduped = manager._dedupe_by_redundancy(fake_results, thr)
        print(f"  _dedupe_by_redundancy(thr={thr:.2f}) "
              f"-> kept {len(deduped)}/{len(fake_results)}")

    # ---------------------------------------------------------------
    # Step 5: search() sanity check (bypass the get_all wrapper)
    # ---------------------------------------------------------------
    print("\n" + "=" * 68)
    print("STEP 5: client.search() sanity check (proposed fix path)")
    print("=" * 68)
    client = manager.provider._get_client_for_user(user_id)
    for qi, qtext in enumerate(QUERIES, 1):
        try:
            raw = client.search(
                query=qtext,
                filters={"user_id": user_id},
                limit=10,
            )
        except Exception as e:
            print(f"  Q{qi} search() ERROR: {e}")
            continue
        norm = manager.provider._normalize_get_all_result(raw)
        scores = [
            (it.get("memory", it.get("content", ""))[:40],
             it.get("score"))
            for it in norm if isinstance(it, dict)
        ]
        print(f"\n  Q{qi}: {qtext!r} -> {len(norm)} results")
        for txt, sc in scores:
            print(f"    score={sc!s:<22} {txt!r}")


if __name__ == "__main__":
    main()

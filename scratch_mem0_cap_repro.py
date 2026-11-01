"""
Diagnostic scratch script — Subtask 2: reproduce the ~2-record cap.

Drives the REAL MemoryManager + REAL Mem0Provider in-process (reading
the real config.yaml, which has adaptive_policy.enabled=true). Mirrors
the pilot's ~6-writes-per-session pattern for ONE user_id, and after
each individual write prints the true stored count for that user's
per-user ChromaDB collection.

NOT permanent code. Delete after the investigation.

Usage:
    .venv/bin/python scratch_mem0_cap_repro.py
"""
import os
import shutil
import tempfile
import uuid

from cerebrum.memory.apis import MemoryQuery

from aios.memory.manager import MemoryManager
from aios.syscall.memory import MemorySyscall


def make_syscall(agent_name, query):
    """Build a real MemorySyscall as a data holder (never started).

    address_request type-checks for MemorySyscall; it only reads
    .agent_name, .query and getattr barrier_seq/barrier_snapshot.
    """
    sc = MemorySyscall(agent_name, query)
    sc.barrier_seq = 0
    sc.barrier_snapshot = 0
    return sc


def make_add_query(content, user_id, memory_type, owner_agent):
    q = MemoryQuery(
        operation_type="add_memory",
        params={
            "content": content,
            "metadata": {
                "user_id": user_id,
                "memory_type": memory_type,
                "owner_agent": owner_agent,
                "sharing_policy": "shared",
            },
        },
    )
    return q


def true_count(manager, user_id):
    """Count records directly in the user's per-user Mem0 collection,
    bypassing any sharing filter — the ground-truth stored count."""
    provider = manager.provider
    client = provider._get_client_for_user(user_id)
    try:
        res = client.get_all(filters={"user_id": user_id})
    except Exception as e:
        return f"<count error: {e}>"
    return len(provider._normalize_get_all_result(res))


def run_session(label, writes, force_adaptive_off=False):
    print("\n" + "=" * 70)
    print(f"SESSION: {label}"
          f"  (force_adaptive_off={force_adaptive_off})")
    print("=" * 70)

    manager = MemoryManager(provider="mem0")
    if force_adaptive_off:
        manager._adaptive_enabled = False
        manager._static_thresholds_enabled = False

    print(f"adaptive_enabled = {manager._adaptive_enabled}")
    print(f"static_enabled   = "
          f"{getattr(manager, '_static_thresholds_enabled', '?')}")

    # Unique user_id per session so collections don't collide across
    # runs / sessions.
    user_id = f"cap_probe_{uuid.uuid4().hex[:8]}"
    print(f"user_id = {user_id}\n")

    for i, (content, mtype, owner) in enumerate(writes, start=1):
        q = make_add_query(content, user_id, mtype, owner)
        syscall = make_syscall(owner, q)
        resp = manager.address_request(syscall)
        cnt = true_count(manager, user_id)
        print(
            f"  write {i:>2} [{mtype:<13}] "
            f"success={getattr(resp, 'success', '?')!s:<5} "
            f"memory_id={str(getattr(resp, 'memory_id', None))[:10]:<10} "
            f"-> stored_count={cnt}"
        )

    final = true_count(manager, user_id)
    print(f"\n  FINAL stored_count for {user_id}: {final}")
    return final


# --- Write sets ------------------------------------------------------

# Genuinely distinct content, ~6 writes, mirroring a session:
# 1 profile, 1 task_context, 4 distinct conversation turns.
DISTINCT_WRITES = [
    ('{"name": "Alex Chen", "role": "backend engineer", '
     '"location": "Seattle", "prefers": "Python and Go"}',
     "profile", "ProfileAgent"),
    ('{"task": "migrate the billing service from REST to gRPC", '
     '"deadline": "Q3", "priority": "high"}',
     "task_context", "TaskAgent"),
    ("User asked how to configure TLS certificates for the "
     "internal load balancer running on port 8443.",
     "conversation", "AssistantAgent"),
    ("User wants to know the best pandas method to pivot a "
     "dataframe of quarterly sales figures by region.",
     "conversation", "AssistantAgent"),
    ("User is debugging a race condition in a Rust tokio task "
     "that only appears under high concurrency load.",
     "conversation", "AssistantAgent"),
    ("User asked for a recommendation on vector databases for "
     "a RAG pipeline handling 50 million document chunks.",
     "conversation", "AssistantAgent"),
]

# Near-identical conversation content (control): all about the
# same narrow topic, phrased almost the same.
NEAR_IDENTICAL_WRITES = [
    ('{"name": "Alex Chen", "role": "backend engineer"}',
     "profile", "ProfileAgent"),
    ('{"task": "migrate the billing service", "priority": "high"}',
     "task_context", "TaskAgent"),
    ("User asked how to configure TLS certificates.",
     "conversation", "AssistantAgent"),
    ("User asked about configuring TLS certificates.",
     "conversation", "AssistantAgent"),
    ("User asked how to set up TLS certificates.",
     "conversation", "AssistantAgent"),
    ("User asked how to configure the TLS certificate.",
     "conversation", "AssistantAgent"),
]


if __name__ == "__main__":
    results = {}

    # Variation A: distinct content, config as-is (adaptive ON).
    results["A: distinct, adaptive ON (config)"] = run_session(
        "distinct content, adaptive gate ON (config default)",
        DISTINCT_WRITES,
    )

    # Variation B: distinct content, gates forced OFF (baseline).
    results["B: distinct, gates OFF"] = run_session(
        "distinct content, all gates forced OFF",
        DISTINCT_WRITES,
        force_adaptive_off=True,
    )

    # Variation C: near-identical content, adaptive ON.
    results["C: near-identical, adaptive ON (config)"] = run_session(
        "near-identical content, adaptive gate ON (config default)",
        NEAR_IDENTICAL_WRITES,
    )

    # Variation D: near-identical content, gates forced OFF.
    results["D: near-identical, gates OFF"] = run_session(
        "near-identical content, all gates forced OFF",
        NEAR_IDENTICAL_WRITES,
        force_adaptive_off=True,
    )

    print("\n" + "#" * 70)
    print("SUMMARY (final stored_count per variation; 6 writes each)")
    print("#" * 70)
    for k, v in results.items():
        print(f"  {k:<45} -> {v}")

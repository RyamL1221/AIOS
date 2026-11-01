"""
Diagnostic scratch script — Subtask 2: characterize the search() score
saturation empirically.

Confirms Subtask 1's traced formula at scale:
    combined_score = min( (semantic + bm25 + entity) / max_possible , 1.0 )
and on the AIOS ChromaDB path (no bm25, no entity, L2 space) this
reduces to  min(raw_L2_distance, 1.0).

For every (query, result) pair it logs the RAW L2 distance alongside
the clamped mem0 search() score, keyed by memory_id, so we can test
directly whether score==1.0 <=> distance>=1.0 regardless of relevance.

Real MemoryManager + real Mem0Provider, real config. No mocking.
NOT permanent code.

Usage:
    .venv/bin/python scratch_saturation_probe.py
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


# A larger, relevance-graded corpus: several distinct topical clusters
# so some queries have a clearly-relevant target and most content is
# irrelevant to any given query.
CORPUS = [
    # profile / task
    ('{"name": "Alex Chen", "role": "backend engineer", '
     '"location": "Seattle", "prefers": "Python and Go"}', "profile"),
    ('{"current_project": "billing service gRPC migration", '
     '"deadline": "Q3", "priority": "high"}', "task_context"),
    # TLS cluster
    ("User asked how to configure TLS certificates for the internal "
     "load balancer on port 8443.", "conversation"),
    ("User asked how to set up TLS certificates for the internal "
     "load balancer on port 8443.", "conversation"),
    # data / pandas
    ("User wants the best pandas method to pivot a dataframe of "
     "quarterly sales figures by region.", "conversation"),
    ("User asked about grouping a pandas dataframe by month and "
     "computing rolling averages.", "conversation"),
    # rust concurrency
    ("User is debugging a race condition in a Rust tokio task under "
     "high concurrency load.", "conversation"),
    ("User asked why a Rust async mutex deadlocks when held across "
     "an await point.", "conversation"),
    # vector db / RAG
    ("User asked for a vector database recommendation for a RAG "
     "pipeline over 50 million document chunks.", "conversation"),
    # unrelated everyday topics (noise)
    ("User asked for a good recipe for sourdough bread with a "
     "long overnight fermentation.", "conversation"),
    ("User wanted tips on training for a first marathon in under "
     "four hours.", "conversation"),
    ("User asked which houseplants tolerate low light in a north "
     "facing apartment.", "conversation"),
]

# Queries spanning: near-exact match, on-topic, loosely related, and
# clearly-irrelevant-to-everything.
QUERIES = [
    ("near-exact TLS",
     "How do I configure TLS certificates for the internal load "
     "balancer on port 8443?"),
    ("on-topic pandas", "pandas pivot dataframe by region"),
    ("on-topic rust", "Rust tokio race condition under load"),
    ("loose: databases", "database recommendation"),
    ("loose: user identity", "What is the user's name and role?"),
    ("IRRELEVANT: astronomy",
     "What is the surface temperature of the planet Venus?"),
    ("IRRELEVANT: cooking-vs-code",
     "How long should I boil an egg for a soft yolk?"),
    ("IRRELEVANT: sports-history",
     "Who won the 1998 FIFA World Cup final?"),
]


def raw_distances_for(collection, query_embedding, n):
    """Query the underlying Chroma collection directly to get raw L2
    distances keyed by memory id."""
    res = collection.query(
        query_embeddings=[list(query_embedding)],
        n_results=n,
    )
    ids = res["ids"][0]
    dists = res["distances"][0]
    return {ids[i]: float(dists[i]) for i in range(len(ids))}


def main():
    manager = MemoryManager(provider="mem0")
    provider = manager.provider
    user_id = f"sat_probe_{uuid.uuid4().hex[:8]}"
    print(f"user_id = {user_id}")

    for content, mt in CORPUS:
        add(manager, content, user_id, mt, "assistant_agent"
            if mt == "conversation" else
            ("profile_agent" if mt == "profile" else "task_agent"))
    print(f"accumulated {len(CORPUS)} memories\n")

    client = provider._get_client_for_user(user_id)
    # Reach the underlying chroma collection + embedder for raw
    # distance measurement.
    chroma_store = client.vector_store
    collection = chroma_store.collection
    embedder = client.embedding_model

    all_rows = []  # (query_label, dist, clamped_score, relevant?, text)

    for label, qtext in QUERIES:
        # mem0 search() -> clamped score
        raw = client.search(
            query=qtext, filters={"user_id": user_id}, limit=20,
        )
        norm = provider._normalize_get_all_result(raw)
        by_id_score = {}
        for it in norm:
            if isinstance(it, dict):
                by_id_score[it.get("id")] = (
                    it.get("score"),
                    (it.get("memory", it.get("content", "")) or "")[:46],
                )

        # raw L2 distances via direct chroma query with same embedding
        q_emb = embedder.embed(qtext, "search")
        dist_by_id = raw_distances_for(collection, q_emb, len(CORPUS))

        print("=" * 72)
        print(f"QUERY [{label}]: {qtext!r}")
        print(f"{'raw_L2_dist':>12} {'clamped':>8} {'min(d,1)':>9}   text")
        # Sort by raw distance ascending (true relevance order).
        for mid, dist in sorted(dist_by_id.items(), key=lambda x: x[1]):
            score, text = by_id_score.get(mid, (None, "<not in search>"))
            predicted = min(dist, 1.0)
            match = "" if (score is None) else (
                "" if abs(score - predicted) < 1e-6 else "  <-- MISMATCH")
            print(f"{dist:12.4f} {str(score):>8} {predicted:9.4f}"
                  f"   {text!r}{match}")
            all_rows.append((label, dist, score, text))

    # ---- Aggregate distribution ----
    print("\n" + "#" * 72)
    print("AGGREGATE: raw L2 distance distribution across all "
          f"{len(all_rows)} (query,result) pairs")
    print("#" * 72)
    dists = [d for _, d, _, _ in all_rows]
    below = [d for d in dists if d < 1.0]
    at_or_above = [d for d in dists if d >= 1.0]
    print(f"  total pairs: {len(dists)}")
    print(f"  distance < 1.0 (usable, sub-ceiling): {len(below)} "
          f"({100*len(below)/len(dists):.1f}%)")
    print(f"  distance >= 1.0 (clamped to 1.0):     {len(at_or_above)} "
          f"({100*len(at_or_above)/len(dists):.1f}%)")
    if dists:
        sd = sorted(dists)
        print(f"  min={sd[0]:.4f}  "
              f"p25={sd[len(sd)//4]:.4f}  "
              f"median={sd[len(sd)//2]:.4f}  "
              f"p75={sd[3*len(sd)//4]:.4f}  "
              f"max={sd[-1]:.4f}")

    # ---- Discriminator test: do clamped==1.0 rows span a wide range
    # of raw distances (i.e. relevance info destroyed)? ----
    clamped_1 = [d for _, d, s, _ in all_rows
                 if s is not None and abs(s - 1.0) < 1e-6]
    if clamped_1:
        print("\n  Rows clamped to score==1.0:")
        print(f"    count={len(clamped_1)}  "
              f"raw-dist range = [{min(clamped_1):.4f}, "
              f"{max(clamped_1):.4f}]")
        print("    -> all these collapse to the SAME score 1.0 despite "
              "spanning the above distance range (ranking info lost).")

    # ---- Confirm the equivalence score==1.0  <=>  dist>=1.0 ----
    viol = [(d, s) for _, d, s, _ in all_rows
            if s is not None and ((s >= 1.0) != (d >= 1.0 - 1e-9))]
    print(f"\n  score>=1.0 XOR dist>=1.0 violations: {len(viol)} "
          f"(0 == clamp is purely a function of crossing dist>=1.0)")
    if viol:
        for d, s in viol[:10]:
            print(f"    dist={d:.4f} score={s}")


if __name__ == "__main__":
    main()

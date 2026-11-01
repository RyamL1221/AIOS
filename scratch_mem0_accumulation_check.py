"""Local Ollama-only accumulation sanity check (no Azure, no kernel).

Question: does the Mem0 write path actually PERSIST and ACCUMULATE
records for a single user_id across sequential adds? The real-scale run
showed total_stored_for_user pinned at 1-2 regardless of how many adds
fired. This drives the real Mem0Provider (ollama LLM + nomic-embed-text
embedder, per config.yaml) directly and reports the store count after
each write.

Disposable scratch script — not a committed test.
"""
import sys, os, uuid, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aios.config.config_manager import config
from aios.memory.providers.factory import ProviderFactory
from aios.memory.note import MemoryNote

mem_cfg = config.get_memory_config() or {}
mem0_cfg = mem_cfg.get("mem0", {}) or {}
print("mem0 llm provider:", mem0_cfg.get("llm", {}).get("provider"),
      "model:", mem0_cfg.get("llm", {}).get("config", {}).get("model"))
print("mem0 embedder:", mem0_cfg.get("embedder", {}).get("provider"),
      mem0_cfg.get("embedder", {}).get("config", {}).get("model"))

prov = ProviderFactory.create("mem0", mem0_cfg)

uid = f"acc_check_{uuid.uuid4().hex[:8]}"
print(f"\nuser_id = {uid}\n")

# Distinct, fact-rich contents (profile + evolving task_context-like),
# the kind of content the harness writes.
contents = [
    '{"user_name": "Jordan Lee", "preferred_tools": ["Python", "PyTorch"], "role": "ML researcher"}',
    '{"current_project": "sentiment model", "goals": ["improve accuracy 10%"], "next_steps": ["refine preprocessing"]}',
    '{"current_project": "sentiment model", "goals": ["improve accuracy 10%"], "next_steps": ["add BERT embeddings"]}',
    '{"current_project": "sentiment model", "blockers": ["slow inference"], "next_steps": ["profile runtime"]}',
    '{"current_project": "sentiment model", "next_steps": ["try DistilBERT for speed"]}',
    "User: what should I focus on next?\nAssistant: Profile the runtime to find the BERT bottleneck.",
]


def store_count(user_id):
    """Count records currently stored for user_id via the provider's
    own get_all path."""
    client = prov._get_client_for_user(user_id)
    try:
        raw = client.get_all(filters={"user_id": user_id})
        return len(prov._normalize_get_all_result(raw))
    except Exception as e:
        return f"<err {e}>"


print("step | add_success | memory_id | store_count_after")
for i, c in enumerate(contents):
    note = MemoryNote(content=c, metadata={
        "user_id": uid, "owner_agent": "acc_agent",
        "memory_type": "profile" if i == 0 else (
            "conversation" if i == len(contents) - 1 else "task_context"),
        "sharing_policy": "shared",
    })
    resp = prov.add_memory(note)
    cnt = store_count(uid)
    print(f"{i:4} | {getattr(resp,'success','?')!s:11} | "
          f"{str(getattr(resp,'memory_id',None))[:12]:12} | {cnt}")

final = store_count(uid)
print(f"\nFINAL store_count for {uid}: {final}")
print("EXPECT: grows toward ~6 if accumulation works; stuck at 1-2 = the bug reproduced.")

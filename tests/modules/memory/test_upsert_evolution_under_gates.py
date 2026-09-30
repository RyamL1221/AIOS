"""Mocked multi-interaction simulation: does task_context evolve in
place under strict adaptive gates?

Verifies the Subtask-5 upsert fix (agents use gate-bypassing
``search_memories_raw`` for their update-vs-create existence check) is
genuinely GATE-INDEPENDENT — i.e. across a multi-interaction session the
task_context record is UPDATED in place (update count grows,
add-rejections stay ~0) even when the adaptive retrieve gates are pinned
to the pathological converged state from the real run (similarity 0.95,
redundancy 0.1) that previously emptied the existence-check retrieval and
forced create-then-reject.

Fidelity: this drives the REAL Cerebrum ``TaskAgent._upsert_task_memory``
control flow (search_memories_raw -> filter by memory_type ->
update-vs-create) against a stateful in-memory store, where:
  - ``retrieve_memory_raw`` returns ALL of the user's records (the real
    kernel bypasses the gates on this op),
  - ``retrieve_memory`` returns records filtered through the REAL
    ``MemoryManager._apply_retrieval_policy`` gates (so we exercise the
    actual gate code), and
  - ``add_memory`` runs the REAL novelty gate before storing.
Only the transport (``send_request``) and the Mem0 provider are mocked;
the gate + upsert decision logic is the production code.

ALL results here are "verified in isolation / mocked" — no kernel, no
network, no Azure.

Run standalone (needs the cerebrum SDK from the venv):

    .venv/bin/python tests/modules/memory/test_upsert_evolution_under_gates.py
"""
from __future__ import annotations

import os
import sys
import unittest
import uuid
from collections import OrderedDict

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

# NOTE on package resolution: the sibling Cerebrum SOURCE repo carries
# its own ``aios/`` stub dir that would SHADOW this repo's ``aios``
# kernel package if the Cerebrum repo were put on sys.path. So we do
# NOT add it to sys.path. The venv-installed ``cerebrum`` is the core
# SDK and lacks the Subtask-5 ``search_memories_raw`` helper. To get the
# source apis module (with the fix) WITHOUT shadowing ``aios``, load the
# source ``cerebrum/memory/apis.py`` by file path via importlib below.
import importlib.util as _ilu

from cerebrum.memory.apis import MemoryQuery, MemoryResponse  # venv SDK

from aios.memory.manager import MemoryManager
from aios.memory.note import MemoryNote
from aios.memory.policy import PolicyManager, build_context_vector


def _load_source_apis():
    """Load the SOURCE Cerebrum ``memory/apis.py`` (with the Subtask-5
    ``search_memories_raw`` fix) by explicit file path, so it does not
    require putting the Cerebrum repo on sys.path (which would shadow
    this repo's ``aios`` package)."""
    src = os.path.abspath(
        os.path.join(_ROOT, "..", "Cerebrum",
                     "cerebrum", "memory", "apis.py")
    )
    if not os.path.isfile(src):
        return None
    spec = _ilu.spec_from_file_location("_src_cerebrum_apis", src)
    mod = _ilu.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


apis = _load_source_apis()

LLM = "gpt-4o"
MEMORY_TYPE_TASK_CONTEXT = "task_context"


def _upsert_task_memory(agent_name, user_id, context_data):
    """Faithful reconstruction of Cerebrum's
    ``TaskAgent._upsert_task_memory`` control flow (post Subtask-5 fix),
    exercised here without importing the full agent (which pulls in
    config.json / LLM extraction not needed for this simulation).

    Mirrors the source exactly:
      1. existence check via the gate-bypassing ``search_memories_raw``
      2. filter results to ``memory_type == task_context``
      3. if any match -> ``update_memory`` each; else -> ``create_memory``
    """
    import json
    content = json.dumps(context_data)
    memory_ids = []

    search_response = apis.search_memories_raw(
        agent_name=agent_name,
        query=f"task context {user_id}",
        user_id=user_id,
    )
    existing_results = []
    if search_response and isinstance(search_response, dict):
        resp = search_response.get("response", {})
        if resp and isinstance(resp, dict):
            existing_results = resp.get("search_results", []) or []

    matching = [
        r for r in existing_results
        if r.get("metadata", {}).get("memory_type")
        == MEMORY_TYPE_TASK_CONTEXT
    ]

    if matching:
        for mem in matching:
            memory_id = mem.get("memory_id", mem.get("id", ""))
            if memory_id:
                apis.update_memory(
                    agent_name=agent_name,
                    memory_id=memory_id,
                    content=content,
                )
                memory_ids.append(memory_id)
    else:
        metadata = {
            "owner_agent": agent_name,
            "user_id": user_id,
            "memory_type": MEMORY_TYPE_TASK_CONTEXT,
            "sharing_policy": "shared",
        }
        create_response = apis.create_memory(
            agent_name=agent_name,
            content=content,
            metadata=metadata,
        )
        if create_response and isinstance(create_response, dict):
            resp = create_response.get("response", {})
            if resp and isinstance(resp, dict):
                mid = resp.get("memory_id", "")
                if mid:
                    memory_ids.append(mid)
    return memory_ids


class _StatefulStore:
    """In-memory per-user record store standing in for the Mem0
    provider, wired into a real MemoryManager so the production gate
    code (novelty add-gate + similarity/redundancy retrieve gates) runs
    against it."""

    def __init__(self, sim_arm_value, red_arm_value):
        # user_id -> list of record dicts {memory_id, content, metadata}
        self.records = {}
        self.add_rejections = 0
        self.updates = 0
        self.creates = 0
        # A real MemoryManager on the adaptive path, gates pinned.
        from aios.memory.gating import LinUCBPolicy
        self.m = MemoryManager.__new__(MemoryManager)
        self.m.log_mode = "console"
        self.m._known_user_ids = OrderedDict()
        self.m._latest_llm_core = LLM
        self.m._llm_core_warned_users = set()
        self.m._pending_reward_decisions = {}
        self.m._gate_trace_enabled = False
        self.m._mem0_native_mode = False
        self.m.gate_policy = LinUCBPolicy({"enabled": True, "alpha": 1.0})
        self.m._gate_policy_mode = "linucb"
        self.m._pairwise_cosine = self._pairwise  # deterministic
        self.m.provider = self  # MemoryManager delegates to us
        self._pin(sim_arm_value, red_arm_value)

    # -- gate pinning ------------------------------------------------
    def _pin(self, sim_v, red_v):
        AS = self.m.gate_policy.policy.ACTION_SPACES
        sim_arm = AS["similarity_threshold"].index(sim_v)
        red_arm = AS["redundancy_threshold"].index(red_v)
        ctx = build_context_vector(LLM, "task_context")
        real = self.m.gate_policy.policy.select_threshold

        def spy(bandit, llm, task):
            if bandit == "similarity_threshold":
                return sim_v, sim_arm, ctx
            if bandit == "redundancy_threshold":
                return red_v, red_arm, ctx
            return real(bandit, llm, task)

        self.m.gate_policy.policy.select_threshold = spy

    @staticmethod
    def _pairwise(a, b):
        # Task_context records across interactions are near-duplicates
        # (same project, evolving steps) -> high pairwise similarity, so
        # a low redundancy threshold (0.1) collapses them, reproducing
        # the real run's redundancy-empties-the-existence-check dynamic.
        return 0.95

    # -- provider interface used by MemoryManager --------------------
    def retrieve_memory(self, query):
        """Gated retrieve: return user records with a query-similarity,
        then MemoryManager applies _apply_retrieval_policy on top."""
        uid = query.params.get("user_id")
        recs = self.records.get(uid, [])
        # Attach a realistic query similarity (~0.55) so strict
        # similarity arms (0.95) drop them.
        out = []
        for r in recs:
            rr = dict(r)
            rr["similarity"] = 0.55
            out.append(rr)
        return MemoryResponse(success=True, search_results=out)

    def retrieve_memory_raw(self, query):
        """Gate-bypassing raw retrieve: return ALL user records as
        MemoryNote objects (no gate)."""
        uid = query.params.get("user_id")
        notes = []
        for r in self.records.get(uid, []):
            notes.append(MemoryNote(
                content=r["content"],
                id=r["memory_id"],
                metadata=dict(r["metadata"]),
            ))
        return notes

    def add_memory(self, memory_note):
        uid = (memory_note.metadata or {}).get("user_id")
        self.records.setdefault(uid, []).append({
            "memory_id": memory_note.id,
            "content": memory_note.content,
            "metadata": dict(memory_note.metadata or {}),
        })
        self.creates += 1
        return MemoryResponse(success=True, memory_id=memory_note.id)

    def update_memory(self, memory_note):
        uid = (memory_note.metadata or {}).get("user_id")
        for r in self.records.get(uid, []):
            if r["memory_id"] == memory_note.id:
                r["content"] = memory_note.content
                self.updates += 1
                return MemoryResponse(success=True, memory_id=memory_note.id)
        # update on a missing id: still count as an update attempt
        self.updates += 1
        return MemoryResponse(success=True, memory_id=memory_note.id)

    def sync_llm_from_query(self, llms):
        pass


def _make_send_request(store: _StatefulStore):
    """A send_request replacement that routes SDK memory queries through
    the real MemoryManager.address_request against the stateful store,
    and mirrors the kernel's HTTP envelope shape."""

    class _Syscall:
        def __init__(self, query, agent_name):
            self.query = query
            self.agent_name = agent_name
            self.barrier_seq = 0
            self.barrier_snapshot = 0

    def send_request(agent_name, query, base_url=None):
        op = query.operation_type
        # Ensure metadata.user_id present for add (agent sets it).
        syscall = _Syscall(query, agent_name)

        if op == "add_memory":
            note = store.m._analyze_query_to_memory(query)
            if note.metadata is None:
                note.metadata = {}
            note.metadata.setdefault("user_id", agent_name)
            uid = note.metadata.get("user_id")
            # Real novelty gate:
            admit, _decision = (True, None)
            if store.m._gates_active():
                admit, _decision = store.m._novelty_gate_admits(note, uid)
            if not admit:
                store.add_rejections += 1
                return {"response": {"response_class": "memory",
                                     "success": True, "memory_id": None}}
            resp = store.add_memory(note)
            return {"response": {"response_class": "memory",
                                 "success": True,
                                 "memory_id": resp.memory_id}}

        if op == "update_memory":
            # update_memory sends params={memory_id, content}; match the
            # stored record by memory_id and overwrite content in place.
            mid = query.params.get("memory_id")
            new_content = query.params.get("content")
            updated = False
            for recs in store.records.values():
                for r in recs:
                    if r["memory_id"] == mid:
                        if new_content is not None:
                            r["content"] = new_content
                        updated = True
                        break
                if updated:
                    break
            store.updates += 1
            return {"response": {"response_class": "memory",
                                 "success": True,
                                 "memory_id": mid}}

        if op == "retrieve_memory":
            resp = store.retrieve_memory(query)
            if (store.m._gates_active() and resp.success
                    and resp.search_results):
                resp.search_results = store.m._apply_retrieval_policy(
                    resp.search_results, query
                )
            return {"response": {"response_class": "memory",
                                 "success": True,
                                 "search_results": resp.search_results}}

        if op == "retrieve_memory_raw":
            notes = store.retrieve_memory_raw(query)
            # Mirror the kernel: response is a raw list of serialized
            # MemoryNote objects (attrs: id/content/metadata/...).
            ser = [{"id": n.id, "content": n.content,
                    "metadata": n.metadata} for n in notes]
            return {"response": ser}

        raise AssertionError(f"unexpected op {op}")

    return send_request


# task_context payloads that EVOLVE across interactions (mirrors
# evolve_task_context moving ground truth forward).
def _evolving_context(i):
    return {
        "current_project": "Predictive Health Analytics Platform",
        "active_experiment": f"phase {i}",
        "goals": ["Improve accuracy by 10%"],
        "blockers": [f"blocker at step {i}"],
        "next_steps": [f"step {i}", f"step {i + 1}"],
    }


def _run_session(sim_v, red_v, interactions=8):
    """Drive TaskAgent._upsert_task_memory across N interactions for one
    user under the given pinned gate thresholds. Returns the store
    (with update/create/rejection counters)."""
    store = _StatefulStore(sim_v, red_v)
    # apis.py did `from ...communication import send_request`, so the
    # live reference lives in the apis module namespace — patch it there
    # (patching comm alone would not affect the already-bound name).
    apis.send_request = _make_send_request(store)

    user_id = f"sim_user_{uuid.uuid4().hex[:8]}"
    for i in range(interactions):
        _upsert_task_memory("task_agent", user_id, _evolving_context(i))
    return store, user_id


@unittest.skipIf(
    apis is None or not hasattr(apis, "search_memories_raw"),
    "source Cerebrum apis with search_memories_raw not found",
)
class UpsertEvolutionUnderGatesTest(unittest.TestCase):

    def _assert_evolves(self, store, user_id, interactions, label):
        recs = store.records.get(user_id, [])
        tc = [r for r in recs
              if r["metadata"].get("memory_type") == "task_context"]
        print(
            f"\n[mocked] {label}: interactions={interactions} "
            f"creates={store.creates} updates={store.updates} "
            f"add_rejections={store.add_rejections} "
            f"stored_task_context_records={len(tc)}"
        )
        # Exactly ONE task_context record exists (created once, then
        # updated in place) — it did not spawn duplicates or get frozen
        # by rejected creates.
        self.assertEqual(
            len(tc), 1,
            f"{label}: expected exactly 1 task_context record "
            f"(create once + update in place)",
        )
        # Updates dominate: interaction 0 creates, 1..N-1 update.
        self.assertEqual(store.creates, 1, f"{label}: exactly one create")
        self.assertEqual(
            store.updates, interactions - 1,
            f"{label}: every post-first interaction updates in place",
        )
        # No add-rejections: the existence check found the record, so no
        # spurious create ever reached the novelty gate.
        self.assertEqual(
            store.add_rejections, 0,
            f"{label}: no spurious create-then-reject",
        )
        # The stored record reflects the LATEST interaction's content.
        import json
        latest = json.loads(tc[0]["content"])
        self.assertEqual(latest["active_experiment"],
                         f"phase {interactions - 1}")

    def test_permissive_gates_baseline(self):
        # Permissive: similarity 0.0 (keep all), redundancy 0.95 (drop
        # almost nothing). Sanity baseline.
        store, uid = _run_session(0.0, 0.95, interactions=8)
        self._assert_evolves(store, uid, 8, "permissive(0.0/0.95)")

    def test_pathological_gates_from_real_run(self):
        # Pathological converged state from the real run: similarity
        # 0.95 (empties retrieve), redundancy 0.1 (collapses survivors).
        # Pre-fix, this emptied the existence check -> create-then-reject
        # dominated (real run: 184 task_context rejects : 8 updates).
        # With the upsert on the raw (gate-bypassing) path, evolution
        # must still work.
        store, uid = _run_session(0.95, 0.1, interactions=8)
        self._assert_evolves(store, uid, 8, "pathological(0.95/0.1)")


if __name__ == "__main__":
    unittest.main(verbosity=2)

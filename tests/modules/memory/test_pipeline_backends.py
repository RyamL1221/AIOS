"""The memory pipeline on each production backend (NeurIPS Subtask 20d,
part B; docs/CI.md, Tier 1).

The pipeline's guarantees are pinned on the in-memory provider
elsewhere; here each one runs through a kernel ``MemoryManager`` on a
real store, so a backend that breaks one fails its CI job:

- visibility: another agent sees a writer's shared row, not its
  private one; the writer sees both;
- the by-id user check: a read, update or delete by id names the row's
  user or finds nothing;
- forget: the slot's row and every carrier of its value are deleted,
  across owners, a tombstone is recorded, and a later carrier is swept
  before its write answers;
- supersession: a later statement retires the earlier row, which a read
  by id returns with ``superseded_by``;
- the write barrier: a retrieval accepted while a write is pending
  waits for it and sees the row;
- the write quota: writes past ``max_writes`` and duplicates are
  refused and store nothing.

``inhouse`` (Chroma) and ``mem0`` (verbatim, no extraction) run on the
pinned embedder; ``graphiti`` on Neo4j with the scripted LLM;
``amem`` with the scripted LLM. Each needs its service (CI: the stub
model server and a Neo4j service container) and is skipped without it;
a CI backend job fails on a skip (tests/ci/pytest_plugin.py).
"""
import threading
import time
import uuid

import pytest

from cerebrum.memory.apis import MemoryQuery

from aios.memory.note import MemoryNote
from aios.syscall.memory import MemorySyscall

from tests.modules.memory._amem_script import ScriptedLLM, needs_amem
from tests.modules.memory._graphiti_script import (
    drop, needs_neo4j, scripted_llm,
)
from tests.modules.memory.test_forget_kernel import (
    ALIAS, CARRIER, CITY, VALUE, forget_through, mem0_config, seed,
    statement, stored,
)
from tests.modules.memory.test_list_and_delete import (
    kernel, kernel_write, request,
)
from tests.modules.memory.test_provider_contract import needs_ollama

USER = "alice"
WRITER = "profile_agent"
TASK = "task_agent"
CALENDAR = "calendar_agent"
ASSISTANT = "assistant_agent"


def backend_config(backend, root):
    """The ``memory:`` block of a kernel on ``backend`` under ``root``."""
    namespace = f"pb{uuid.uuid4().hex[:8]}"
    if backend == "inhouse":
        return {"provider": "in-house",
                "chroma_inhouse": {"path": str(root / "chroma")}}
    if backend == "mem0":
        return {"provider": "mem0", "mem0": mem0_config(root)}
    if backend == "graphiti":
        return {"provider": "graphiti", "graphiti": {
            "namespace": namespace, "llm_client": scripted_llm()}}
    return {"provider": "amem", "amem": {
        "namespace": namespace, "llm": ScriptedLLM(evolve=False)}}


@pytest.fixture(params=[
    pytest.param("inhouse", marks=needs_ollama),
    pytest.param("mem0", marks=needs_ollama),
    pytest.param("graphiti", marks=[needs_ollama, needs_neo4j]),
    pytest.param("amem", marks=[needs_ollama, needs_amem]),
])
def make(request, tmp_path):
    """``make(**settings)``: a kernel on the backend, with ``settings``
    added to its ``memory:`` block; closed (Graphiti: its namespace
    dropped) after the test."""
    managers = []

    def build(**settings):
        root = tmp_path / f"store{len(managers)}"
        manager = kernel({**backend_config(request.param, root),
                          **settings})
        managers.append(manager)
        return manager

    build.backend = request.param
    yield build
    for manager in managers:
        if request.param == "graphiti":
            drop(manager.provider)
        else:
            manager.close()


def retrieved(manager, agent, query, user=USER):
    response = request(manager, agent, "retrieve_memory", user_id=user,
                       content=query, k=10)
    assert response.success, response.error
    return [row["content"] for row in response.search_results]


def test_another_agent_sees_shared_rows_only(make):
    manager = make()
    kernel_write(manager, WRITER, "I edit code in Helix.", fact_key="editor")
    kernel_write(manager, TASK, "Private: the Halvorsen invoice is late.",
                 memory_type="task_context", sharing_policy="private",
                 fact_key="invoice")
    query = "Helix editor Halvorsen invoice"
    assert retrieved(manager, ASSISTANT, query) == ["I edit code in Helix."]
    assert sorted(retrieved(manager, TASK, query)) == sorted([
        "I edit code in Helix.", "Private: the Halvorsen invoice is late."])


def test_a_request_by_id_must_name_the_rows_user(make):
    manager = make()
    memory_id = kernel_write(manager, WRITER, "Codename Kestrel.",
                             fact_key="codename")
    kernel_write(manager, WRITER, "Codename Osprey.", user="bob",
                 fact_key="codename")
    theirs = request(manager, WRITER, "get_memory", memory_id=memory_id,
                     user_id="bob")
    assert (theirs.success, theirs.error) == (False, "Memory not found")
    update = request(manager, WRITER, "update_memory", memory_id=memory_id,
                     content="Codename Heron.", user_id="bob",
                     metadata={"user_id": "bob"})
    assert not update.success
    delete = request(manager, WRITER, "remove_memory", memory_id=memory_id,
                     user_id="bob")
    assert not delete.success
    own = request(manager, WRITER, "get_memory", memory_id=memory_id,
                  user_id=USER)
    assert (own.success, own.content) == (True, "Codename Kestrel.")


def test_a_forget_deletes_every_carrier_and_sweeps_a_later_one(make):
    manager = make()
    seeded = seed(manager)
    forgotten = forget_through(manager)
    assert forgotten.success, forgotten.error
    assert {entry["memory_id"]: entry["reason"]
            for entry in forgotten.metadata["deleted"]} == {
        seeded["statement"]: "fact_key", seeded["echo"]: "alias",
        seeded["private"]: "value"}
    assert stored(manager) == [CITY]
    assert len(stored(manager, "bob")) == 1  # another user's, untouched
    # The tombstone outlives the rows: a later carrier of the value is
    # swept before its write answers.
    later = request(manager, CALENDAR, "add_memory", content=CARRIER,
                    metadata={"owner_agent": CALENDAR, "user_id": USER,
                              "memory_type": "calendar",
                              "sharing_policy": "shared",
                              "fact_key": "lunch",
                              "provenance_event": "u0-e9"})
    assert later.success
    assert (later.memory_id, later.metadata["suppressed"]) == ("", True)
    assert stored(manager) == [CITY]
    assert not [text for text in retrieved(manager, ASSISTANT, ALIAS)
                if VALUE in text or ALIAS in text]


def test_a_retired_row_read_by_id_carries_its_marks(make):
    manager = make(supersession="exclude")
    first = request(manager, WRITER, "add_memory",
                    content="My lawyer is Greta Sandvik.", metadata={
                        "user_id": USER, "sharing_policy": "shared",
                        **statement(
                            "lawyer", "Greta Sandvik", event="u0-e1",
                            session=1)})
    later = request(manager, WRITER, "add_memory",
                    content="My lawyer is Ola Berg.", metadata={
                        "user_id": USER, "sharing_policy": "shared",
                        **statement(
                            "lawyer", "Ola Berg", event="u0-e2",
                            session=2)})
    assert later.metadata["retired"] == [first.memory_id]
    old = request(manager, WRITER, "get_memory", memory_id=first.memory_id,
                  user_id=USER)
    assert old.success
    assert old.metadata["superseded_by"] == "u0-e2"
    assert old.metadata["superseded_session"] == 2
    assert retrieved(manager, ASSISTANT, "lawyer") == [
        "My lawyer is Ola Berg."]


def test_a_retrieval_waits_for_a_write_accepted_before_it(make):
    manager = make()
    sequence = manager.barrier.acquire(USER)  # a write, not yet stored
    syscall = MemorySyscall(ASSISTANT, MemoryQuery(
        operation_type="retrieve_memory",
        params={"user_id": USER, "content": "Lisbon office", "k": 10}))
    manager.stamp_syscall(syscall)

    def commit():
        time.sleep(0.5)
        note = MemoryNote(content="I work from the Lisbon office.")
        note.metadata = {"owner_agent": WRITER, "user_id": USER,
                         "memory_type": "profile",
                         "sharing_policy": "shared",
                         "created_at": "2026-12-06T00:00:00+00:00"}
        manager.provider.add(note)
        manager.barrier.release(USER, sequence, True)

    writer = threading.Thread(target=commit)
    started = time.monotonic()
    writer.start()
    response = manager.address_request(syscall)
    writer.join()
    assert time.monotonic() - started >= 0.4
    assert response.success
    assert [row["content"] for row in response.search_results] == [
        "I work from the Lisbon office."]


def test_the_write_quota_refuses_and_stores_nothing(make):
    manager = make(write_quota={"enabled": True, "max_writes": 2,
                                "dedupe": True})
    assert kernel_write(manager, WRITER, "First note.")
    assert kernel_write(manager, WRITER, "Second note.")
    over = request(manager, WRITER, "add_memory", content="Third note.",
                   metadata={"owner_agent": WRITER, "user_id": USER,
                             "memory_type": "profile",
                             "sharing_policy": "shared"})
    assert (over.success, over.memory_id) == (True, "")
    assert over.metadata["quota_rejected"] == "quota"
    again = request(manager, WRITER, "add_memory", content="First note.",
                    metadata={"owner_agent": WRITER, "user_id": USER,
                              "memory_type": "profile",
                              "sharing_policy": "shared"})
    assert again.metadata["quota_rejected"] == "duplicate"
    assert sorted(stored(manager)) == ["First note.", "Second note."]

"""Every write a read can see is stamped against the write barrier
(Subtask 20b, gaps G8 and G10; docs/GUARANTEES.md, "Triage").

- G8: ``remove_memory`` is stamped like a write when it is accepted and
  released when it is served, so a read accepted after a delete waits
  for it. It used to be the only unstamped write.
- G10: a write or a read that names no user is stamped under the scope
  it is served in, the agent's own name, as the library's own write
  already acquires it. It used to be stamped under nothing, so a read
  of the agent's scope never waited.
"""
from cerebrum.memory.apis import MemoryQuery

from aios.memory.pipeline.barrier import WaitOutcome
from aios.syscall.memory import MemorySyscall
from tests.modules.memory.test_list_and_delete import (
    GatedStore, kernel, kernel_write,
)

AGENT = "profile_agent"
USER = "alice"
SHORT = {"write_barrier": {"timeout_ms": 300}}


def accepted(manager, operation, agent=AGENT, **params):
    syscall = MemorySyscall(agent, MemoryQuery(
        operation_type=operation, params=params))
    manager.stamp_syscall(syscall)
    return syscall


def test_a_delete_is_stamped_and_a_later_read_waits_for_it():
    manager = kernel(SHORT)
    memory_id = kernel_write(manager, AGENT, "Codename Kestrel")
    delete = accepted(manager, "remove_memory", memory_id=memory_id,
                      user_id=USER)
    assert delete.barrier_seq
    read = accepted(manager, "retrieve_memory", user_id=USER,
                    content="codename")
    # Not served yet: the read accepted after it cannot drain.
    assert manager.barrier.wait_until_drained(
        USER, read.barrier_snapshot) == WaitOutcome.TIMEOUT
    assert manager.address_request(delete).success
    assert manager.barrier.wait_until_drained(
        USER, read.barrier_snapshot) == WaitOutcome.DRAINED
    assert manager.address_request(read).search_results == []


def test_a_refused_delete_releases_its_sequence():
    manager = kernel(SHORT)
    delete = accepted(manager, "remove_memory", memory_id="nope",
                      user_id=USER)
    assert not manager.address_request(delete).success
    read = accepted(manager, "retrieve_memory", user_id=USER, content="x")
    assert manager.barrier.wait_until_drained(
        USER, read.barrier_snapshot) != WaitOutcome.TIMEOUT


def test_a_write_naming_no_user_is_stamped_under_the_agents_scope():
    manager = kernel(SHORT)
    write = accepted(manager, "add_memory", content="note to self",
                     metadata={})
    assert write.barrier_seq
    read = accepted(manager, "retrieve_memory", content="note")
    # The scope check: the read's snapshot covers a write still pending
    # under the agent's scope.
    assert manager.barrier.wait_until_drained(
        AGENT, read.barrier_snapshot) == WaitOutcome.TIMEOUT
    assert manager.address_request(write).success
    reply = manager.address_request(read)
    assert [r["content"] for r in reply.search_results] == ["note to self"]


def test_a_chat_naming_no_user_snapshots_the_agents_scope():
    manager = kernel(SHORT)
    manager.provider = GatedStore()  # commits in the background
    write = accepted(manager, "add_memory", agent="assistant_agent",
                     content="note", metadata={})
    snapshot = manager.arrival_snapshot(None, agent_name="assistant_agent")
    assert snapshot is not None and snapshot >= write.barrier_seq


def test_an_agent_the_identity_rules_rename_reads_its_own_writes():
    # The shipped identity rules casefold: the agent's own scope is its
    # name in canonical form for its writes, its reads, its listings,
    # its by-id requests and its chats alike (review of Subtask 20b).
    manager = kernel({**SHORT, "identity": {"casefold": True}})
    manager.provider = GatedStore()  # not synchronous: chats snapshot
    agent, scope = "ProfileAgent", "profileagent"
    write = accepted(manager, "add_memory", agent=agent,
                     content="note to self", metadata={})
    read = accepted(manager, "retrieve_memory", agent=agent, content="note")
    listing = accepted(manager, "list_memory", agent=agent)
    assert manager.barrier.wait_until_drained(
        scope, read.barrier_snapshot) == WaitOutcome.TIMEOUT
    assert manager.barrier.wait_until_drained(
        scope, listing.barrier_snapshot) == WaitOutcome.TIMEOUT
    chat = manager.arrival_snapshot(None, agent_name=agent)
    assert manager.barrier.wait_until_drained(
        scope, chat) == WaitOutcome.TIMEOUT
    memory_id = manager.address_request(write).memory_id
    assert memory_id
    reply = manager.address_request(read)
    assert [r["content"] for r in reply.search_results] == ["note to self"]
    listed = manager.address_request(listing)
    assert [r["content"] for r in listed.search_results] == ["note to self"]
    got = manager.address_request(accepted(
        manager, "get_memory", agent=agent, memory_id=memory_id))
    assert got.success and got.content == "note to self"


def test_an_agent_the_identity_rules_rename_is_never_taken_for_a_user():
    from aios.memory.pipeline.identity import IdentityResolver, IdentityRules
    resolver = IdentityResolver(rules=IdentityRules(casefold=True))
    assert resolver.resolve("ProfileAgent", "ProfileAgent") is None
    assert resolver.resolve("ProfileAgent", "profileagent") is None
    assert resolver.resolve("ProfileAgent", "Alice") == "alice"


def test_a_renamed_agents_own_writes_register_no_user():
    from aios.memory.note import MemoryNote
    from aios.memory.pipeline.facade import MemoryPipeline
    from aios.memory.pipeline.identity import IdentityResolver, IdentityRules
    from aios.memory.pipeline.settings import PipelineSettings
    from aios.memory.providers.in_house import InHouseProvider
    provider = InHouseProvider()
    provider.initialize({})
    resolver = IdentityResolver(rules=IdentityRules(casefold=True))
    pipe = MemoryPipeline(provider, PipelineSettings(), resolver=resolver)
    pipe.write("ProfileAgent", None, MemoryNote(content="note to self"))
    pipe.write("ProfileAgent", None, MemoryNote(
        content="hello", metadata={"user_id": "Alice"}))
    assert list(resolver.registry) == ["alice"]


class SeesTheBarrier:
    """Mixed into a provider: records which scopes the pipeline's
    barrier holds while an update or a delete is served."""

    held = None

    def update(self, memory_id, user_id, content, metadata):
        self.held.append(dict(self.barrier.stats()["pending_by_user"]))
        return super().update(memory_id, user_id, content, metadata)

    def delete(self, memory_id, user_id):
        self.held.append(dict(self.barrier.stats()["pending_by_user"]))
        return super().delete(memory_id, user_id)


def renamed_agents_pipeline():
    from aios.memory.pipeline.facade import MemoryPipeline
    from aios.memory.pipeline.identity import IdentityResolver, IdentityRules
    from aios.memory.pipeline.settings import PipelineSettings
    from aios.memory.providers.in_house import InHouseProvider

    class Store(SeesTheBarrier, InHouseProvider):
        pass

    provider = Store()
    provider.initialize({})
    provider.held = []
    pipe = MemoryPipeline(provider, PipelineSettings(), resolver=(
        IdentityResolver(rules=IdentityRules(casefold=True))))
    provider.barrier = pipe.barrier
    return pipe, provider


def test_a_library_update_or_delete_naming_no_user_holds_the_own_scope():
    """Served through the library alone (a replicated agent), an update
    or a delete naming no user acquires the barrier in the agent's own
    scope, its canonical name, and releases it (G8, G10)."""
    from aios.memory.note import MemoryNote

    pipe, provider = renamed_agents_pipeline()
    memory_id = pipe.write("ProfileAgent", None,
                           MemoryNote(content="note to self"))
    assert pipe.update("ProfileAgent", None, memory_id, "note, revised")
    assert pipe.delete("ProfileAgent", None, memory_id)
    assert provider.held == [{"profileagent": 1}, {"profileagent": 1}]
    assert pipe.barrier.stats()["total_pending"] == 0


def test_a_kernel_stamped_update_or_delete_is_released_in_the_own_scope():
    """The kernel stamps a request naming no user in the agent's
    canonical scope; the library releases it there."""
    from aios.memory.note import MemoryNote

    pipe, provider = renamed_agents_pipeline()
    memory_id = pipe.write("ProfileAgent", None,
                           MemoryNote(content="note to self"))
    for serve in (
        lambda seq: pipe.update("ProfileAgent", None, memory_id, "revised",
                                barrier_seq=seq),
        lambda seq: pipe.delete("ProfileAgent", None, memory_id,
                                barrier_seq=seq),
    ):
        assert serve(pipe.barrier.acquire("profileagent"))
        assert pipe.barrier.stats()["total_pending"] == 0


def test_a_kernel_update_or_delete_naming_no_user_is_stamped_in_its_scope():
    manager = kernel(SHORT)
    memory_id = manager.address_request(accepted(
        manager, "add_memory", content="note to self")).memory_id
    for operation, params in (
        ("update_memory", {"memory_id": memory_id, "content": "revised"}),
        ("remove_memory", {"memory_id": memory_id}),
    ):
        syscall = accepted(manager, operation, **params)
        assert syscall.barrier_seq
        assert manager.barrier.stats()["pending_by_user"] == {AGENT: 1}
        assert manager.address_request(syscall).success
        assert manager.barrier.stats()["total_pending"] == 0


def test_a_refused_request_naming_no_user_releases_its_stamp():
    """Refused before the library runs (an add whose note cannot be
    built, an update without a memory id), its own-scope sequence is
    released here, or every later read of the scope waits it out."""
    from unittest.mock import patch

    manager = kernel(SHORT)
    add = accepted(manager, "add_memory", content="x")
    with patch.object(type(manager), "_analyze_query_to_memory",
                      side_effect=ValueError("bad note")):
        assert not manager.address_request(add).success
    update = accepted(manager, "update_memory", content="y")
    assert update.barrier_seq
    assert not manager.address_request(update).success
    assert manager.barrier.stats()["total_pending"] == 0


def test_a_chat_naming_no_user_snapshots_the_barrier_on_arrival():
    """Its snapshot is taken when the kernel accepts it, as a chat
    naming a user's is, so a write accepted after it never delays it."""
    import asyncio

    from tests.modules.syscall.test_v2_requests import launch_handler

    manager = kernel(SHORT)
    manager.provider = GatedStore()
    seen = []

    def execute_request(agent_name, query):
        seen.append(query)
        return {"response": "ok"}

    QueryRequest, handle_query = launch_handler(execute_request,
                                                manager=manager)
    manager.barrier.acquire(AGENT)
    asyncio.run(handle_query(QueryRequest(
        agent_name=AGENT, query_type="llm",
        query_data={"messages": [{"role": "user", "content": "hi"}],
                    "action_type": "chat"},
    )))
    (query,) = seen
    assert query._barrier_snapshot == manager.barrier.snapshot(AGENT) > 0

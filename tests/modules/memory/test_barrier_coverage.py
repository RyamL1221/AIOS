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
    assert read.barrier_snapshot >= write.barrier_seq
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

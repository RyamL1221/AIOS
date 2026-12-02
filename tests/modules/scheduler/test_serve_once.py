"""Each accepted request is served once, in the order it was stamped
(Subtask 20b, gaps G26 and G27; docs/GUARANTEES.md, "Triage").

- G26: the scheduler marks a syscall done before it wakes the waiting
  thread, so the waiter never sees a served request as unfinished; and
  a memory syscall is never submitted a second time. Before, the event
  was set first, and the waiter could resubmit the request (a second
  service, without its session token) or fail on its timing.
- G27: a stamp and its enqueue happen under one lock, so a read
  accepted on the event loop while a write is being submitted from a
  pool thread is queued after the write whose sequence it waits for.
"""
import threading
import time
from unittest.mock import MagicMock, patch

from cerebrum.memory.apis import MemoryQuery

from aios.scheduler.fifo_scheduler import FIFOScheduler
from aios.scheduler.rr_scheduler import RRScheduler
from aios.syscall.memory import MemorySyscall
from aios.syscall.syscall import SyscallExecutor
from tests.modules.memory.test_list_and_delete import kernel

USER = "alice"
QUEUE = "aios.syscall.syscall.global_memory_req_queue_add_message"


class WatchedEvent(threading.Event):
    """Records the syscall's status and end time when it is set."""

    def __init__(self, syscall):
        super().__init__()
        self.syscall, self.seen = syscall, None

    def set(self):
        self.seen = (self.syscall.get_status(),
                     self.syscall.get_end_time())
        super().set()


def scheduler(cls):
    instance = cls.__new__(cls)
    instance.logger = MagicMock()
    return instance


def served(cls):
    syscall = MemorySyscall("profile_agent", MemoryQuery(
        operation_type="list_memory", params={"user_id": USER}))
    syscall.set_status("active")
    syscall.event = WatchedEvent(syscall)
    cls._execute_syscall(scheduler(cls), syscall, lambda s: "answer",
                         "Memory")
    return syscall


def test_the_fifo_scheduler_marks_a_syscall_done_before_waking_it():
    status, end_time = served(FIFOScheduler).event.seen
    assert status == "done" and end_time is not None


def test_the_round_robin_scheduler_marks_it_done_before_waking_it():
    status, end_time = served(RRScheduler).event.seen
    assert status == "done" and end_time is not None


def test_a_memory_syscall_is_never_submitted_twice():
    executor = SyscallExecutor()
    submitted = []

    def submit(agent, query, syscall_id, session_token=None):
        syscall = MemorySyscall(agent, query)
        syscall.set_status("executing")  # its thread ends unmarked
        syscall.set_response({"response": "first"})
        syscall.set_created_time(time.time())
        syscall.event.set()
        syscall.start()
        submitted.append(syscall)
        return syscall

    executor._submit = submit
    query = MemoryQuery(operation_type="add_memory",
                        params={"content": "c", "metadata": {}})
    result = executor._execute_syscall("profile_agent", query)
    assert len(submitted) == 1
    assert result["response"] == {"response": "first"}


def test_a_read_accepted_during_a_writes_submit_is_queued_after_it():
    manager = kernel()
    executor = SyscallExecutor()
    executor.memory_manager = manager
    queued, stamped = [], threading.Event()
    real_stamp = manager.stamp_syscall

    def slow_stamp(syscall):
        real_stamp(syscall)
        if syscall.query.operation_type == "add_memory":
            stamped.set()
            time.sleep(0.3)  # between the stamp and the enqueue

    write = MemoryQuery(operation_type="add_memory", params={
        "content": "c", "metadata": {"user_id": USER}})
    read = MemoryQuery(operation_type="retrieve_memory", params={
        "content": "c", "user_id": USER})
    with patch.object(manager, "stamp_syscall", slow_stamp), \
            patch(QUEUE, queued.append), \
            patch.object(MemorySyscall, "start", lambda self: None):
        writer = threading.Thread(
            target=executor._submit, args=("profile_agent", write, 1))
        writer.start()
        assert stamped.wait(5)
        executor._submit("assistant_agent", read, 2)
        writer.join(5)
    assert [s.query.operation_type for s in queued] == [
        "add_memory", "retrieve_memory"]
    assert queued[1].barrier_snapshot >= queued[0].barrier_seq

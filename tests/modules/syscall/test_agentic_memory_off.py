"""``add_agentic_memory`` is refused unless the deployment turns it on
(Subtask 20b, G9; docs/GUARANTEES.md, "Triage").

The operation stamps its write only after two model calls, serves its
retrieval in the agent's own scope without waiting, sends its
sub-requests without the session token, and its evolution step never
updates a row. No benchmark sends it, and the claims leave it out. Off
by default (``memory.agentic_memory: false``), it is answered with
``success`` false before any model call or memory syscall.
"""
from unittest.mock import MagicMock

from cerebrum.memory.apis import MemoryQuery

from aios.syscall.syscall import SyscallExecutor
from tests.modules.memory.test_list_and_delete import kernel


def agentic_query():
    return MemoryQuery(operation_type="add_agentic_memory", params={
        "content": "I moved to Tallinn.", "metadata": {"user_id": "alice"},
    })


def executor_for(manager):
    executor = SyscallExecutor()
    executor.memory_manager = manager
    executor.execute_memory_content_analyze = MagicMock()
    executor._submit = MagicMock()
    return executor


def test_it_is_refused_by_default_before_anything_runs():
    manager = kernel()
    assert manager.agentic_memory is False
    executor = executor_for(manager)
    reply = executor.accept_memory("profile_agent", agentic_query())()
    assert not reply["response"].success
    assert "agentic_memory" in reply["response"].error
    executor.execute_memory_content_analyze.assert_not_called()
    executor._submit.assert_not_called()


def test_without_a_memory_manager_it_is_refused():
    executor = SyscallExecutor()
    executor.execute_memory_content_analyze = MagicMock(
        side_effect=RuntimeError("reached the analysis"))
    reply = executor.execute_request("profile_agent", agentic_query())
    assert not reply["response"].success


def test_it_runs_when_the_deployment_turns_it_on():
    manager = kernel({"agentic_memory": True})
    executor = executor_for(manager)
    executor.execute_memory_content_analyze.side_effect = RuntimeError(
        "reached the analysis")
    try:
        executor.execute_request("profile_agent", agentic_query())
    except RuntimeError as e:
        assert "reached the analysis" in str(e)
    executor.execute_memory_content_analyze.assert_called_once()


def test_the_shipped_configs_turn_it_off():
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3]
    for name in ("config.yaml.example", "config.yaml"):
        path = root / "aios" / "config" / name
        if not path.exists():
            continue
        memory = yaml.safe_load(path.read_text())["memory"]
        assert memory.get("agentic_memory") is False, name

"""Who owns a row and who may ask (Subtask 20b, gap G1;
docs/GUARANTEES.md, "Triage").

- A row whose ``owner_agent`` is missing, empty or not a string is no
  agent's own and is visible to nobody, shared or not.
- A write is owned by the agent that wrote it, whatever owner it names.
- The kernel refuses a request whose agent name is empty or blank.
"""
import asyncio
import logging

import pytest
from fastapi import HTTPException

from aios.memory.note import MemoryNote
from aios.memory.pipeline.facade import MemoryPipeline
from aios.memory.pipeline.settings import PipelineSettings
from aios.memory.pipeline.visibility import Visibility, apply_sharing_filter
from aios.memory.providers.in_house import InHouseProvider

from tests.modules.syscall.test_v2_requests import launch_handler

USER = "alice"


def pipeline():
    provider = InHouseProvider()
    provider.initialize({})
    return MemoryPipeline(provider, PipelineSettings(), tombstones=None)


@pytest.mark.parametrize("owner", [None, "", 7, ["a"], {"name": "a"}])
def test_a_row_without_a_string_owner_is_visible_to_nobody(owner):
    metadata = {"user_id": USER, "sharing_policy": "shared"}
    if owner is not None:
        metadata["owner_agent"] = owner
    for agent in ("assistant_agent", ""):
        assert apply_sharing_filter(
            [metadata], agent, USER, "shared", lambda m: m) == []
        assert apply_sharing_filter(
            [metadata], agent, USER, None, lambda m: m) == []
        assert not Visibility.can_read(agent, metadata)
        assert not Visibility.can_write(agent, metadata)


def test_a_shared_row_with_an_owner_is_still_read_by_others():
    metadata = {"user_id": USER, "sharing_policy": "shared",
                "owner_agent": "profile_agent"}
    assert Visibility.can_read("assistant_agent", metadata)
    assert apply_sharing_filter(
        [metadata], "assistant_agent", USER, "shared", lambda m: m
    ) == [metadata]


def test_a_write_is_owned_by_its_writer_whatever_it_names(caplog):
    pipe = pipeline()
    note = MemoryNote(content="My manager is Ana.", metadata={
        "user_id": USER, "owner_agent": "profile_agent",
        "sharing_policy": "private",
    })
    with caplog.at_level(logging.WARNING):
        memory_id = pipe.write("task_agent", None, note)
    stored = pipe.provider.get(memory_id, USER)
    assert stored.metadata["owner_agent"] == "task_agent"
    assert "claimed owner" in caplog.text
    # The writer can read, list and delete it; the claimed owner cannot.
    assert pipe.read("task_agent", USER, memory_id) is not None
    assert pipe.read("profile_agent", USER, memory_id) is None
    assert not pipe.delete("profile_agent", USER, memory_id)
    assert pipe.delete("task_agent", USER, memory_id)


def test_a_write_whose_owner_is_an_object_still_has_an_owner():
    """A JSON object as owner used to be stored as no owner at all:
    the provider drops nested dicts."""
    pipe = pipeline()
    note = MemoryNote(content="x", metadata={
        "user_id": USER, "owner_agent": {"name": "a"},
        "sharing_policy": "shared",
    })
    memory_id = pipe.write("task_agent", None, note)
    assert pipe.provider.get(memory_id, USER).metadata[
        "owner_agent"] == "task_agent"


@pytest.mark.parametrize("name", ["", " ", "\t"])
@pytest.mark.parametrize("query_type", ["memory", "llm"])
def test_the_kernel_refuses_an_empty_agent_name(name, query_type):
    seen = []

    def execute_request(agent_name, query):
        seen.append(query)
        return {"response": "ok"}

    QueryRequest, handle_query = launch_handler(execute_request)
    query_data = (
        {"operation_type": "add_memory",
         "params": {"content": "c", "metadata": {"user_id": USER}}}
        if query_type == "memory" else
        {"messages": [{"role": "user", "content": "hi"}],
         "action_type": "chat"}
    )
    with pytest.raises(HTTPException) as refused:
        asyncio.run(handle_query(QueryRequest(
            agent_name=name, query_type=query_type, query_data=query_data,
        )))
    assert refused.value.status_code == 400
    assert seen == []

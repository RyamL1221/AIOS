"""The kernel's own conversation turn is filed and counted as the chat
it answers (Subtask 20b, gaps G7, G28, G21 and G23;
docs/GUARANTEES.md, "Triage").

- G7, G28: the turn is filed for the chat's bound user, also when
  injection is off or raised. It used to take the injector's resolved
  user, which is None then, so the user's words were filed under the
  agent's name, beyond the user's forget.
- G21: the turn counts in the write quota's bucket of the chat's kernel
  session, as every other write of the session does.
- G23: a turn the quota rejected, or a sweep suppressed, is logged as
  such, not as stored.
"""
import logging
from unittest.mock import patch

from cerebrum.llm.apis import LLMQuery
from cerebrum.memory.apis import MemoryQuery

from aios.memory.context_injector import ContextInjector
from aios.memory.conversation_extractor import ConversationExtractor
from aios.memory.pipeline.facade import MemoryPipeline
from aios.syscall.memory import MemorySyscall
from aios.syscall.syscall import SyscallExecutor
from tests.modules.memory.test_forget_kernel import statement
from tests.modules.memory.test_list_and_delete import kernel, request
from tests.modules.memory.test_session_recency import InlineThread

AGENT = "assistant_agent"
USER = "alice"
TOKEN = "t" * 32


def executor_for(manager, injector_config):
    executor = SyscallExecutor()
    executor.memory_manager = manager
    executor.context_injector = ContextInjector(manager, injector_config)
    executor.conversation_extractor = ConversationExtractor(
        manager, {"auto_extract": True})
    executor.execute_llm_syscall = lambda agent, query: {
        "response": "Your lawyer is Greta Sandvik."}
    return executor


def chat(executor, user=USER, token=None):
    query = LLMQuery(messages=[{"role": "user", "content":
                                "Who is my lawyer?"}], action_type="chat")
    query._request_user_id = user
    if token:
        query._request_session_token = token
    with patch("aios.memory.conversation_extractor.threading.Thread",
               InlineThread):
        return executor.execute_request(AGENT, query)


def turns(manager, scope):
    return [row for row in manager.provider.list(scope, 100)
            if row.metadata.get("memory_type") == "conversation"]


def test_with_injection_off_the_turn_is_filed_for_the_chats_user():
    manager = kernel()
    chat(executor_for(manager, {"auto_inject": False}))
    assert len(turns(manager, USER)) == 1
    assert turns(manager, AGENT) == []


def test_when_injection_raises_the_turn_is_filed_for_the_chats_user():
    manager = kernel()
    executor = executor_for(manager, {"auto_inject": True})
    with patch.object(MemoryPipeline, "inject",
                      side_effect=RuntimeError("store down")):
        reply = chat(executor)
    assert reply["injection_diagnostics"]["injection_error"]
    assert len(turns(manager, USER)) == 1
    assert turns(manager, AGENT) == []


def test_a_forget_reaches_the_turn_of_a_chat_without_injection():
    """G28's part the kernel can fix: the turn quoted the value and was
    filed outside the user's partition, beyond the forget."""
    manager = kernel()
    assert request(manager, "profile_agent", "add_memory",
                   content="My lawyer is Greta Sandvik.", metadata={
                       "user_id": USER, "sharing_policy": "shared",
                       **statement("lawyer", "Greta Sandvik")}).success
    chat(executor_for(manager, {"auto_inject": False}))
    forget = request(manager, "profile_agent", "forget_memory",
                     user_id=USER, fact_key="lawyer")
    assert forget.success
    for scope in (USER, AGENT):
        assert not [r for r in manager.provider.list(scope, 100)
                    if "Sandvik" in r.content]


def test_a_chat_naming_no_user_still_files_its_turn_in_the_agents_scope():
    manager = kernel()
    chat(executor_for(manager, {"auto_inject": False}), user=None)
    assert len(turns(manager, AGENT)) == 1


def quota_kernel():
    return kernel({"write_quota": {"enabled": True, "max_writes": 1,
                                   "dedupe": False}})


def test_the_turn_counts_in_its_kernel_sessions_bucket():
    manager = quota_kernel()
    chat(executor_for(manager, {"auto_inject": False}), token=TOKEN)
    assert len(turns(manager, USER)) == 1
    # The session's one write is spent: the assistant's next write in
    # the same session is rejected.
    syscall = MemorySyscall(AGENT, MemoryQuery(
        operation_type="add_memory",
        params={"content": "another", "metadata": {"user_id": USER}},
    ))
    syscall.session_token = TOKEN
    manager.stamp_syscall(syscall)
    reply = manager.address_request(syscall)
    assert reply.metadata["quota_rejected"] == "quota"


def test_a_rejected_turn_is_logged_as_rejected(caplog):
    manager = quota_kernel()
    executor = executor_for(manager, {"auto_inject": False})
    with caplog.at_level(logging.INFO):
        chat(executor, token=TOKEN)
        chat(executor, token=TOKEN)
    assert len(turns(manager, USER)) == 1
    lines = [r.getMessage() for r in caplog.records
             if "conversation" in r.getMessage().lower()]
    assert sum("Stored conversation memory" in line for line in lines) == 1
    assert any("not stored" in line and "quota" in line for line in lines)


def test_the_query_handler_carries_the_chats_session_token():
    import asyncio

    from tests.modules.syscall.test_v2_requests import launch_handler

    manager = kernel()
    token = manager.open_session(USER)
    seen = []

    def execute_request(agent_name, query):
        seen.append(query)
        return {"response": "ok"}

    QueryRequest, handle_query = launch_handler(execute_request,
                                                manager=manager)
    asyncio.run(handle_query(QueryRequest(
        agent_name=AGENT, query_type="llm", session_token=token,
        query_data={"messages": [{"role": "user", "content": "hi"}],
                    "action_type": "chat"},
    )))
    (query,) = seen
    assert query._request_user_id == USER
    assert query._request_session_token == token


def test_under_identity_claim_the_turn_still_counts_in_the_tokens_bucket():
    # Under the ablation identity: claim the kernel binds no session, but
    # the token still keys the write quota's bucket (docs/ABLATION.md),
    # for an agent's writes and for the kernel's own turn alike.
    import asyncio

    from tests.modules.syscall.test_v2_requests import launch_handler

    manager = kernel({"ablate": {"identity": "claim"}})
    seen = []

    def execute_request(agent_name, query):
        seen.append(query)
        return {"response": "ok"}

    QueryRequest, handle_query = launch_handler(execute_request,
                                                manager=manager)
    asyncio.run(handle_query(QueryRequest(
        agent_name=AGENT, query_type="llm", session_token="unchecked",
        user_id=USER,
        query_data={"messages": [{"role": "user", "content": "hi"}],
                    "action_type": "chat"},
    )))
    (query,) = seen
    assert query._request_user_id == USER
    assert query._request_session_token == "unchecked"


def test_a_suppressed_turn_is_logged_as_suppressed(caplog):
    """The turn quotes a forgotten value, so the sweep after its write
    removes it: logged as suppressed, not as stored (G23)."""
    manager = kernel()
    assert request(manager, "profile_agent", "add_memory",
                   content="My lawyer is Greta Sandvik.", metadata={
                       "user_id": USER, "sharing_policy": "shared",
                       **statement("lawyer", "Greta Sandvik")}).success
    assert request(manager, "profile_agent", "forget_memory",
                   user_id=USER, fact_key="lawyer").success
    with caplog.at_level(logging.INFO):
        chat(executor_for(manager, {"auto_inject": False}))
    assert turns(manager, USER) == []
    lines = [r.getMessage() for r in caplog.records
             if "conversation" in r.getMessage().lower()]
    assert not any("Stored conversation memory" in line for line in lines)
    assert any("not stored" in line and "suppressed" in line
               for line in lines)

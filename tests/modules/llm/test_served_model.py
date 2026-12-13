"""The model that served a call reaches the caller (NeurIPS Subtask 21,
FC12): LongMemEval's judge is a dated snapshot, and an Azure
deployment's name does not say which one it serves. The LiteLLM reply's
``model`` rides on the syscall and on the /query envelope, a sibling of
``token_usage``."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from cerebrum.llm.apis import LLMQuery

from tests.modules.llm.test_decoding import LLMS_CONFIG, _adapter, _Syscall


def test_the_adapter_records_the_model_that_served_the_call():
    adapter = _adapter("gpt-4o", "azure/gpt-4o")
    query = LLMQuery(messages=[{"role": "user", "content": "hi"}],
                     llms=[{"name": "gpt-4o", "backend": "azure"}])
    syscall = _Syscall(query=query)
    message = SimpleNamespace(content="yes", tool_calls=None)
    reply = SimpleNamespace(choices=[SimpleNamespace(message=message)],
                            usage=None, model="gpt-4o-2024-11-20")
    with patch("aios.llm_core.adapter.litellm.completion",
               MagicMock(return_value=reply)), \
            patch(LLMS_CONFIG, return_value={}):
        adapter.execute_llm_syscall(0, syscall)
    assert syscall.served_model == "gpt-4o-2024-11-20"


def test_the_envelope_carries_the_served_model():
    import aios.syscall.syscall as module
    from aios.syscall.llm import LLMSyscall

    query = LLMQuery(messages=[{"role": "user", "content": "hi"}])

    def scheduled(sc):
        sc.set_start_time(sc.get_created_time())
        sc.set_end_time(sc.get_created_time())
        sc.set_response("ok")
        sc.set_status("done")
        sc.served_model = "gpt-4o-2024-11-20"

    executor = module.SyscallExecutor()
    with patch.object(module, "global_llm_req_queue_add_message",
                      scheduled), \
         patch.object(LLMSyscall, "start", lambda self: None), \
         patch.object(LLMSyscall, "join", lambda self, *a: None):
        result = executor._execute_syscall("agent", query)
    assert result["served_model"] == "gpt-4o-2024-11-20"
    assert LLMSyscall("a", query).served_model is None


def test_max_tokens_from_the_llms_entry_reaches_the_call():
    """LongMemEval's judge caps its reply at 10 tokens; the /query
    handler drops ``max_new_tokens``, so the cap rides on the entry."""
    from tests.modules.llm.test_decoding import _run

    adapter = _adapter("gpt-4o", "azure/gpt-4o")
    kwargs, syscall = _run(adapter, [{"name": "gpt-4o", "backend": "azure",
                                      "temperature": 0.0,
                                      "max_tokens": 10}])
    assert kwargs["max_tokens"] == 10
    assert syscall.decoding["max_tokens"] == 10
    kwargs, syscall = _run(adapter, [{"name": "gpt-4o",
                                      "backend": "azure"}])
    assert kwargs["max_tokens"] == 1000
    assert "max_tokens" not in syscall.decoding


def test_a_first_batch_of_an_unlisted_model_is_served_whole():
    """Two probes at once were the first requests of a model the config
    does not list (Subtask 23a's dry run, a concurrent cell): the first
    registered it, and the second was refused as unavailable."""
    adapter = _adapter("gpt-4o", "azure/gpt-4o")
    adapter.available_llm_names = ["gpt-4o"]

    def register(name):
        adapter.available_llm_names.append(name)
        return True

    syscalls = [_Syscall(query=LLMQuery(
        messages=[{"role": "user", "content": "hi"}],
        llms=[{"name": "qwen2.5:7b", "backend": "ollama"}]))
        for _ in range(3)]
    for syscall in syscalls:
        for name in ("set_status", "set_response", "set_end_time"):
            setattr(syscall, name, MagicMock())
        syscall.event = MagicMock()
    adapter.router = SimpleNamespace(
        get_model_idxs=lambda lists, queries: [0] * len(lists))
    served = []
    with patch.object(adapter, "_dynamic_register_ollama_model", register), \
            patch.object(adapter, "_process_batch_for_model",
                         lambda idx, tasks: served.extend(tasks) or []):
        adapter.execute_llm_syscalls(syscalls)
    assert served == syscalls
    assert not any(sc.set_response.called for sc in syscalls)

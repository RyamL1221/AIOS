"""Unit tests for explicit Ollama context window (num_ctx) — Subtask 5.

No live Ollama required: these test the pure resolution logic and the
client-wrapping behavior against fakes.

Run standalone:
    .venv/bin/python -m pytest tests/modules/llm/test_ollama_context_window.py -q
"""
from __future__ import annotations

import types

import pytest

from aios.llm_core import ollama_context as oc


# ---------------------------------------------------------------------------
# get_ollama_num_ctx / get_embed_num_ctx
# ---------------------------------------------------------------------------

class _FakeConfig:
    """Stand-in for ConfigManager exposing get_llms_config()."""

    def __init__(self, llms_cfg):
        self._llms = llms_cfg

    def get_llms_config(self):
        return self._llms


@pytest.fixture
def patch_config(monkeypatch):
    """Patch the config singleton the helper imports."""
    def _apply(llms_cfg):
        monkeypatch.setattr(
            "aios.config.config_manager.config",
            _FakeConfig(llms_cfg),
            raising=True,
        )
    return _apply


def test_default_when_unset(patch_config):
    patch_config({})  # no context_window key
    assert oc.get_ollama_num_ctx() == oc.DEFAULT_NUM_CTX == 16384


def test_explicit_value(patch_config):
    patch_config({"context_window": 8192})
    assert oc.get_ollama_num_ctx() == 8192


def test_disable_with_nonpositive(patch_config):
    patch_config({"context_window": 0})
    assert oc.get_ollama_num_ctx() is None
    patch_config({"context_window": -5})
    assert oc.get_ollama_num_ctx() is None


def test_noninteger_falls_back_to_default(patch_config):
    patch_config({"context_window": "not-a-number"})
    assert oc.get_ollama_num_ctx() == oc.DEFAULT_NUM_CTX


def test_string_integer_is_coerced(patch_config):
    patch_config({"context_window": "4096"})
    assert oc.get_ollama_num_ctx() == 4096


def test_embed_caps_at_model_max(patch_config):
    patch_config({"context_window": 16384})
    # nomic-embed-text max is 2048 → capped down.
    assert oc.get_embed_num_ctx("nomic-embed-text") == 2048
    assert oc.get_embed_num_ctx("nomic-embed-text:latest") == 2048


def test_embed_uncapped_for_unknown_model(patch_config):
    patch_config({"context_window": 16384})
    # Unknown embed model → no cap, uses the configured value.
    assert oc.get_embed_num_ctx("some-large-embed") == 16384


def test_embed_below_cap_not_raised(patch_config):
    patch_config({"context_window": 1024})
    # Configured below the nomic cap → keep the smaller configured value.
    assert oc.get_embed_num_ctx("nomic-embed-text") == 1024


def test_embed_disabled_when_ctx_disabled(patch_config):
    patch_config({"context_window": 0})
    assert oc.get_embed_num_ctx("nomic-embed-text") is None


# ---------------------------------------------------------------------------
# wrap_mem0_client_num_ctx — injects options.num_ctx into chat + embed
# ---------------------------------------------------------------------------

class _FakeCall:
    """Records the kwargs it was called with; returns a sentinel."""

    def __init__(self):
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return {"ok": True}


def _make_fake_mem0_client():
    """Build a fake Mem0 client with .llm.client.chat and
    .embedding_model.client.embed callables plus a nomic embed config."""
    llm_client = types.SimpleNamespace(chat=_FakeCall())
    llm = types.SimpleNamespace(client=llm_client)

    emb_client = types.SimpleNamespace(embed=_FakeCall())
    emb_cfg = types.SimpleNamespace(model="nomic-embed-text")
    embedding_model = types.SimpleNamespace(client=emb_client, config=emb_cfg)

    return types.SimpleNamespace(llm=llm, embedding_model=embedding_model)


def test_wrap_injects_num_ctx_into_chat_and_embed(patch_config):
    patch_config({"context_window": 16384})
    client = _make_fake_mem0_client()
    # Keep references to the ORIGINAL fakes; wrapping replaces the attrs
    # with closures, so the recorded calls live on the originals.
    orig_chat = client.llm.client.chat
    orig_embed = client.embedding_model.client.embed
    oc.wrap_mem0_client_num_ctx(client)

    # Marker set on both underlying clients.
    assert getattr(client.llm.client, "_aios_num_ctx_wrapped", False) is True
    assert (
        getattr(client.embedding_model.client, "_aios_num_ctx_wrapped", False)
        is True
    )

    # Chat call gets the full 16384.
    client.llm.client.chat(model="qwen2.5:7b", messages=[])
    _args, kwargs = orig_chat.calls[-1]
    assert kwargs["options"]["num_ctx"] == 16384

    # Embed call gets the nomic cap (2048), not 16384.
    client.embedding_model.client.embed(model="nomic-embed-text", input="x")
    _args, kwargs = orig_embed.calls[-1]
    assert kwargs["options"]["num_ctx"] == 2048


def test_wrap_preserves_existing_options(patch_config):
    patch_config({"context_window": 16384})
    client = _make_fake_mem0_client()
    orig_chat = client.llm.client.chat
    oc.wrap_mem0_client_num_ctx(client)

    # Caller-supplied options are preserved; num_ctx is added via setdefault.
    client.llm.client.chat(
        model="qwen2.5:7b", messages=[], options={"temperature": 0.5}
    )
    _args, kwargs = orig_chat.calls[-1]
    assert kwargs["options"]["temperature"] == 0.5
    assert kwargs["options"]["num_ctx"] == 16384


def test_wrap_does_not_override_explicit_num_ctx(patch_config):
    patch_config({"context_window": 16384})
    client = _make_fake_mem0_client()
    orig_chat = client.llm.client.chat
    oc.wrap_mem0_client_num_ctx(client)

    # An explicit num_ctx passed by the caller wins (setdefault semantics).
    client.llm.client.chat(
        model="qwen2.5:7b", messages=[], options={"num_ctx": 999}
    )
    _args, kwargs = orig_chat.calls[-1]
    assert kwargs["options"]["num_ctx"] == 999


def test_wrap_is_idempotent(patch_config):
    patch_config({"context_window": 16384})
    client = _make_fake_mem0_client()
    first_chat = client.llm.client.chat
    oc.wrap_mem0_client_num_ctx(client)
    wrapped_once = client.llm.client.chat
    oc.wrap_mem0_client_num_ctx(client)
    wrapped_twice = client.llm.client.chat
    # Second call must not re-wrap (same wrapper object).
    assert wrapped_once is wrapped_twice
    assert wrapped_once is not first_chat


def test_wrap_noop_when_disabled(patch_config):
    patch_config({"context_window": 0})
    client = _make_fake_mem0_client()
    original_chat = client.llm.client.chat
    oc.wrap_mem0_client_num_ctx(client)
    # Disabled → no wrapping at all.
    assert client.llm.client.chat is original_chat
    assert not getattr(client.llm.client, "_aios_num_ctx_wrapped", False)


def test_wrap_safe_on_non_ollama_client(patch_config):
    patch_config({"context_window": 16384})
    # Client with no .llm / .embedding_model must not raise.
    empty = types.SimpleNamespace()
    oc.wrap_mem0_client_num_ctx(empty)  # should be a silent no-op


# ---------------------------------------------------------------------------
# LiteLLM adapter path — num_ctx added to completion_kwargs for ollama/* only
# ---------------------------------------------------------------------------

def _make_adapter():
    """Build a bare LLMAdapter without running __init__ (no config/models)."""
    from aios.llm_core.adapter import LLMAdapter
    a = LLMAdapter.__new__(LLMAdapter)
    a.use_context_manager = False
    a.context_manager = None
    return a


def _fake_litellm_response(text="hi"):
    msg = types.SimpleNamespace(content=text, tool_calls=None)
    choice = types.SimpleNamespace(message=msg)
    return types.SimpleNamespace(
        choices=[choice],
        usage=types.SimpleNamespace(
            prompt_tokens=10, completion_tokens=3, total_tokens=13
        ),
    )


def _fake_syscall():
    return types.SimpleNamespace(
        get_pid=lambda: 1, get_time_limit=lambda: 30
    )


def test_adapter_adds_num_ctx_for_ollama(patch_config, monkeypatch):
    patch_config({"context_window": 16384})
    captured = {}

    def fake_completion(model, **kwargs):
        captured["model"] = model
        captured["kwargs"] = kwargs
        return _fake_litellm_response()

    monkeypatch.setattr(
        "aios.llm_core.adapter.litellm.completion", fake_completion
    )
    a = _make_adapter()
    a._get_model_response(
        model_name="qwen2.5:7b",
        model="ollama/qwen2.5:7b",
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        llm_syscall=_fake_syscall(),
        api_base="http://localhost:11434",
    )
    assert captured["model"] == "ollama/qwen2.5:7b"
    assert captured["kwargs"].get("num_ctx") == 16384


def test_adapter_no_num_ctx_for_non_ollama(patch_config, monkeypatch):
    patch_config({"context_window": 16384})
    captured = {}

    def fake_completion(model, **kwargs):
        captured["kwargs"] = kwargs
        return _fake_litellm_response()

    monkeypatch.setattr(
        "aios.llm_core.adapter.litellm.completion", fake_completion
    )
    a = _make_adapter()
    a._get_model_response(
        model_name="gpt-4o",
        model="azure/gpt-4o",
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        llm_syscall=_fake_syscall(),
        api_base=None,
    )
    # Non-ollama models must NOT receive num_ctx (they carry own limits).
    assert "num_ctx" not in captured["kwargs"]


def test_adapter_omits_num_ctx_when_disabled(patch_config, monkeypatch):
    patch_config({"context_window": 0})  # disabled
    captured = {}

    def fake_completion(model, **kwargs):
        captured["kwargs"] = kwargs
        return _fake_litellm_response()

    monkeypatch.setattr(
        "aios.llm_core.adapter.litellm.completion", fake_completion
    )
    a = _make_adapter()
    a._get_model_response(
        model_name="qwen2.5:7b",
        model="ollama/qwen2.5:7b",
        messages=[{"role": "user", "content": "hi"}],
        tools=None,
        llm_syscall=_fake_syscall(),
        api_base="http://localhost:11434",
    )
    # Disabled → num_ctx not injected (falls back to Ollama default).
    assert "num_ctx" not in captured["kwargs"]


if __name__ == "__main__":
    import sys
    sys.exit(pytest.main([__file__, "-q"]))

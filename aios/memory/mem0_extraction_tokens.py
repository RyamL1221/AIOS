"""Extraction-token capture for native Mem0 mode (Subtask 3).

In native mode (`memory.mem0.mode: native`) Mem0 performs its own LLM
fact extraction inside `client.add(infer=True)`. Those extraction LLM
calls bypass the AIOS `LLMAdapter`, so their token usage is not captured
by the normal `Syscall.set_token_usage` path. This module captures the
per-call prompt/completion tokens of Mem0's extraction LLM and attributes
them to the current trial.

Design (lowest-risk):
- A thin **wrapper** around the Mem0 client's `.llm.generate_response`
  method. Mem0 calls `self.llm.generate_response(...)` once per
  `add(infer=True)` for extraction (see mem0/memory/main.py). We wrap
  that single method and read token usage off the underlying LLM
  response object. This avoids depending on LiteLLM callback internals
  and works for any Mem0 LLM provider whose response carries usage.
- Attribution is via a `contextvars.ContextVar` set around the
  `add` call (see `extraction_trial`). The wrapper accumulates usage
  into a per-context accumulator so concurrent trials on different
  threads/tasks do not cross-contaminate.
- If the provider's response carries no usage object, a tokenizer-based
  ESTIMATE is recorded and clearly flagged (`estimated: True`).

Embedding calls are out of scope (Mem0 embeds separately); this module
only counts extraction (LLM) calls. The number of extraction LLM calls
is recorded so an analysis can see how many bypassed the adapter.
"""
from __future__ import annotations

import contextvars
import logging
from dataclasses import dataclass, field
from typing import Any, Optional

logger = logging.getLogger(__name__)


@dataclass
class ExtractionUsage:
    """Accumulated extraction-LLM token usage for one attribution scope."""

    trial_id: Optional[str] = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    call_count: int = 0          # extraction LLM calls captured
    embedding_call_count: int = 0  # noted only; not tokenized (out of scope)
    estimated: bool = False       # True if ANY call used a tokenizer estimate

    def add_call(
        self,
        prompt_tokens: int,
        completion_tokens: int,
        estimated: bool = False,
    ) -> None:
        self.prompt_tokens += int(prompt_tokens or 0)
        self.completion_tokens += int(completion_tokens or 0)
        self.total_tokens = self.prompt_tokens + self.completion_tokens
        self.call_count += 1
        if estimated:
            self.estimated = True

    def as_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "call_count": self.call_count,
            "embedding_call_count": self.embedding_call_count,
            "estimated": self.estimated,
        }


# Per-context accumulator. Set to a fresh ExtractionUsage inside
# `capture_extraction_usage`; None outside any capture scope (so the
# wrapper is a no-op in kernel mode / normal chat).
_current_usage: contextvars.ContextVar[Optional[ExtractionUsage]] = (
    contextvars.ContextVar("mem0_extraction_usage", default=None)
)


class capture_extraction_usage:
    """Context manager that scopes extraction-token capture to a trial.

    Usage::

        with capture_extraction_usage(trial_id) as usage:
            client.add(messages, user_id=..., infer=True)
        # usage.as_dict() now holds the captured tokens

    Reentrant-safe via ContextVar token save/restore. The wrapper
    (`wrap_client_llm`) reads `_current_usage`; when it is None (outside
    any scope) the wrapper adds nothing, so kernel mode is unaffected.
    """

    def __init__(self, trial_id: Optional[str] = None):
        self.usage = ExtractionUsage(trial_id=trial_id)
        self._token = None

    def __enter__(self) -> ExtractionUsage:
        self._token = _current_usage.set(self.usage)
        return self.usage

    def __exit__(self, *exc) -> None:
        if self._token is not None:
            _current_usage.reset(self._token)
        return None


def _extract_usage_from_response(resp: Any) -> Optional[tuple]:
    """Best-effort (prompt, completion) token read from an LLM response.

    Mem0's LLM wrappers return the completion string, but the raw
    provider response (with `.usage`) may be stashed on the wrapper. We
    check the common shapes; returns None when no usage is available.
    """
    usage = getattr(resp, "usage", None)
    if usage is None and isinstance(resp, dict):
        usage = resp.get("usage")
    if usage is None:
        return None
    pt = (
        getattr(usage, "prompt_tokens", None)
        if not isinstance(usage, dict)
        else usage.get("prompt_tokens")
    )
    ct = (
        getattr(usage, "completion_tokens", None)
        if not isinstance(usage, dict)
        else usage.get("completion_tokens")
    )
    if pt is None and ct is None:
        return None
    return int(pt or 0), int(ct or 0)


def _estimate_tokens(text: str) -> int:
    """Rough tokenizer-free estimate (~4 chars/token), used only when the
    provider gives no usage. Clearly flagged as estimated by the caller.
    """
    if not text:
        return 0
    return max(1, len(text) // 4)


def wrap_client_llm(client: Any) -> None:
    """Wrap a Mem0 client's LLM `generate_response` for token capture.

    Idempotent: a client is wrapped at most once (guarded by a marker
    attribute). Safe no-op if the client has no `.llm` or the LLM has no
    `generate_response`. The wrapper only accumulates when a
    `capture_extraction_usage` scope is active on the current context, so
    it is inert in kernel mode and in normal (non-extraction) use.
    """
    llm = getattr(client, "llm", None)
    if llm is None:
        return
    orig = getattr(llm, "generate_response", None)
    if orig is None or getattr(llm, "_aios_usage_wrapped", False):
        return

    def wrapped(*args, **kwargs):
        resp = orig(*args, **kwargs)
        usage_acc = _current_usage.get()
        if usage_acc is not None:
            parsed = _extract_usage_from_response(resp)
            if parsed is not None:
                pt, ct = parsed
                usage_acc.add_call(pt, ct, estimated=False)
            else:
                # No usage from provider (common for Ollama): estimate
                # from the prompt messages + completion text, flagged.
                messages = kwargs.get("messages")
                if messages is None and args:
                    messages = args[0]
                prompt_text = ""
                if isinstance(messages, list):
                    prompt_text = " ".join(
                        str(m.get("content", ""))
                        for m in messages
                        if isinstance(m, dict)
                    )
                completion_text = resp if isinstance(resp, str) else str(resp)
                usage_acc.add_call(
                    _estimate_tokens(prompt_text),
                    _estimate_tokens(completion_text),
                    estimated=True,
                )
        return resp

    try:
        llm.generate_response = wrapped
        llm._aios_usage_wrapped = True
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("Failed to wrap Mem0 LLM for token capture: %s", e)

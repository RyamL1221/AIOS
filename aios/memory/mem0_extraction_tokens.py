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
    # PRIMARY token metric (Subtask 8): fixed-tokenizer (cl100k_base)
    # logical token count of the FULL extraction prompt text, summed
    # across calls. Distinct from the provider-reported prompt_tokens
    # above (secondary). 0 until a prompt is observed.
    prompt_logical_tokens: int = 0
    # Transient per-call flag: set True by the deep provider-client
    # wrapper when it recorded EXACT usage for the current generate call,
    # so the generate_response fallback wrapper knows not to double-count
    # with an estimate. Not part of as_dict().
    _exact_this_call: bool = field(default=False, repr=False)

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

    def add_prompt_text(self, text: str) -> None:
        """Accumulate the fixed-tokenizer logical token count of an
        extraction prompt (PRIMARY metric). Best-effort; never raises."""
        if not text:
            return
        try:
            from aios.memory.learner.episodes import count_tokens

            self.prompt_logical_tokens += count_tokens(text)
        except Exception:  # pragma: no cover - defensive
            pass

    def as_dict(self) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "call_count": self.call_count,
            "embedding_call_count": self.embedding_call_count,
            "estimated": self.estimated,
            "prompt_logical_tokens": self.prompt_logical_tokens,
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


def _usage_from_ollama_response(resp: Any) -> Optional[tuple]:
    """(prompt, completion) tokens from an Ollama chat response.

    Ollama returns ``prompt_eval_count`` / ``eval_count`` (dict-style or
    attribute-style depending on the client version). Returns None when
    neither is present.
    """
    def _get(obj, key):
        if isinstance(obj, dict):
            return obj.get(key)
        return getattr(obj, key, None)

    pt = _get(resp, "prompt_eval_count")
    ct = _get(resp, "eval_count")
    if pt is None and ct is None:
        return None
    return int(pt or 0), int(ct or 0)


def wrap_client_llm(client: Any) -> None:
    """Wrap a Mem0 client's LLM for extraction-token capture.

    Mem0's ``LLM.generate_response`` returns only the completion STRING —
    it discards the raw provider response (and its ``usage``) internally.
    So to capture EXACT token counts we must wrap one level deeper: the
    underlying provider client's completion call, which does carry usage:

    - OpenAI / Azure: ``llm.client.chat.completions.create`` returns a
      response with ``.usage`` (prompt_tokens / completion_tokens).
    - Ollama: ``llm.client.chat`` returns ``prompt_eval_count`` /
      ``eval_count``.

    We wrap whichever underlying call exists (exact usage), and ALSO wrap
    ``generate_response`` as a **fallback** that records a tokenizer-free
    ESTIMATE only if no exact usage was captured for that call (so a
    provider we don't recognize still yields a flagged estimate rather
    than nothing).

    Idempotent (guarded by a marker attribute per wrapped object). Safe
    no-op if the client has no ``.llm``. The wrappers only accumulate
    when a ``capture_extraction_usage`` scope is active, so they are
    inert in kernel mode and in normal use.
    """
    llm = getattr(client, "llm", None)
    if llm is None:
        return

    # --- 1. Wrap the underlying provider client for EXACT usage. ---
    provider_client = getattr(llm, "client", None)
    if provider_client is not None:
        # OpenAI / Azure: chat.completions.create
        chat = getattr(provider_client, "chat", None)
        completions = getattr(chat, "completions", None) if chat else None
        create = getattr(completions, "create", None) if completions else None
        if create is not None and not getattr(
            completions, "_aios_usage_wrapped", False
        ):
            def wrapped_create(*args, **kwargs):
                resp = create(*args, **kwargs)
                acc = _current_usage.get()
                if acc is not None:
                    parsed = _extract_usage_from_response(resp)
                    if parsed is not None:
                        pt, ct = parsed
                        acc.add_call(pt, ct, estimated=False)
                        acc._exact_this_call = True
                return resp
            try:
                completions.create = wrapped_create
                completions._aios_usage_wrapped = True
            except Exception as e:  # pragma: no cover
                logger.warning(
                    "Failed to wrap OpenAI/Azure completions.create: %s", e
                )
        # Ollama: client.chat (only if it wasn't the OpenAI shape above)
        elif callable(getattr(provider_client, "chat", None)) and not (
            getattr(provider_client, "_aios_usage_wrapped", False)
        ):
            ollama_chat = provider_client.chat

            def wrapped_ollama_chat(*args, **kwargs):
                resp = ollama_chat(*args, **kwargs)
                acc = _current_usage.get()
                if acc is not None:
                    parsed = _usage_from_ollama_response(resp)
                    if parsed is not None:
                        pt, ct = parsed
                        acc.add_call(pt, ct, estimated=False)
                        acc._exact_this_call = True
                return resp
            try:
                provider_client.chat = wrapped_ollama_chat
                provider_client._aios_usage_wrapped = True
            except Exception as e:  # pragma: no cover
                logger.warning("Failed to wrap Ollama client.chat: %s", e)

    # --- 2. Wrap generate_response as an ESTIMATE fallback. ---
    orig = getattr(llm, "generate_response", None)
    if orig is None or getattr(llm, "_aios_usage_wrapped", False):
        return

    def wrapped_generate(*args, **kwargs):
        acc = _current_usage.get()
        # Mark so we can tell if the deeper wrapper recorded exact usage
        # for this call; reset per call.
        if acc is not None:
            acc._exact_this_call = False
        resp = orig(*args, **kwargs)
        if acc is not None:
            # Extract the full prompt text once — used for BOTH the
            # fixed-tokenizer PRIMARY count (always) and the estimate
            # fallback (only when no exact provider usage was captured).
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
            elif isinstance(messages, str):
                prompt_text = messages
            # PRIMARY: fixed-tokenizer logical token count of the full
            # extraction prompt, regardless of whether provider usage
            # (secondary) was captured.
            acc.add_prompt_text(prompt_text)
            if not getattr(acc, "_exact_this_call", False):
                # No exact usage captured by the deeper wrapper → provider
                # secondary usage is an estimate.
                completion_text = (
                    resp if isinstance(resp, str) else str(resp)
                )
                acc.add_call(
                    _estimate_tokens(prompt_text),
                    _estimate_tokens(completion_text),
                    estimated=True,
                )
        return resp

    try:
        llm.generate_response = wrapped_generate
        llm._aios_usage_wrapped = True
    except Exception as e:  # pragma: no cover - defensive
        logger.warning("Failed to wrap Mem0 LLM for token capture: %s", e)

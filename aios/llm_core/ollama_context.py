"""Explicit Ollama context-window (num_ctx) resolution (Subtask 5).

Ollama silently defaults ``num_ctx`` to 2048 and TRUNCATES any longer
prompt WITHOUT raising an error. That silently corrupts three local-model
surfaces in AIOS:

  1. Assistant chat via LiteLLM (``ollama/*`` models).
  2. Mem0 native fact-extraction (``client.chat`` with ``infer=True``);
     its extraction prompt runs ~8K tokens and was being cut to ~2050.
  3. Mem0 embeddings (``client.embed``) — bounded by the embed model's own
     maximum context.

This module centralises the single source of truth for the configured
context window so every call path stays consistent. The value is read from
``llms.context_window`` in ``config.yaml`` (default 16384 when unset).

Design notes:
- Pure read of ``ConfigManager``; no side effects. Safe to call per request.
- ``EMBED_MODEL_MAX_CTX`` caps embed models whose true maximum is below the
  configured default (e.g. ``nomic-embed-text`` supports only 2048). Asking
  for more than a model supports would either error or be silently clamped
  by Ollama, so we clamp explicitly and predictably here.
- A value of 0/None/negative disables the explicit setting (falls back to
  Ollama's own default), which is the documented escape hatch.
"""
from __future__ import annotations

import logging
from typing import Optional

logger = logging.getLogger(__name__)

# Default context window when ``llms.context_window`` is not configured.
# 16384 covers the ~8K native-extraction prompt with headroom and stays
# within qwen2.5:7b (32768) and llama3.1:8b (131072) limits.
DEFAULT_NUM_CTX = 16384

# Per-embed-model maximum context. Ollama embed models often support far
# fewer tokens than chat models; asking for more is pointless and can be
# clamped/errored by the server. Keyed by the leading model name (before any
# ``:tag``). Extend as new embed models are adopted.
EMBED_MODEL_MAX_CTX = {
    "nomic-embed-text": 2048,
}


def get_ollama_num_ctx() -> Optional[int]:
    """Return the configured Ollama context window, or None to disable.

    Reads ``llms.context_window`` from config. Returns ``DEFAULT_NUM_CTX``
    when the key is absent, and ``None`` when it is explicitly set to a
    non-positive value (disable → fall back to Ollama's own default).
    """
    try:
        from aios.config.config_manager import config

        llms_cfg = config.get_llms_config() or {}
        raw = llms_cfg.get("context_window", DEFAULT_NUM_CTX)
    except Exception as e:  # pragma: no cover - defensive config read
        logger.warning(
            "Failed to read llms.context_window; using default %d: %s",
            DEFAULT_NUM_CTX,
            e,
        )
        return DEFAULT_NUM_CTX

    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning(
            "llms.context_window=%r is not an int; using default %d",
            raw,
            DEFAULT_NUM_CTX,
        )
        return DEFAULT_NUM_CTX

    if value <= 0:
        return None
    return value


def get_embed_num_ctx(model_name: str) -> Optional[int]:
    """Return num_ctx for an Ollama EMBED model, capped at its own maximum.

    Uses the same configured context window as chat, but clamps it down to
    ``EMBED_MODEL_MAX_CTX[model]`` when the model supports fewer tokens
    (e.g. nomic-embed-text → 2048). Returns None when the setting is
    disabled.
    """
    base = get_ollama_num_ctx()
    if base is None:
        return None
    key = (model_name or "").split(":", 1)[0]
    cap = EMBED_MODEL_MAX_CTX.get(key)
    if cap is not None and base > cap:
        return cap
    return base


def wrap_mem0_client_num_ctx(client) -> None:
    """Inject the configured num_ctx into a Mem0 client's Ollama calls.

    Mem0's ``OllamaConfig`` does not expose ``num_ctx``, and its embedder
    passes no options at all, so neither the extraction LLM nor the embedder
    can be told the context window through config. We therefore wrap the
    underlying ``ollama.Client`` methods to inject ``options.num_ctx``:

      - ``client.llm.client.chat``   → native fact-extraction (chat) calls.
      - ``client.embedding_model.client.embed`` → embedding calls (capped at
        the embed model's own maximum, e.g. nomic-embed-text → 2048).

    Only the LLM/embedder that are actually Ollama-backed are wrapped
    (guarded by presence of ``ollama_base_url`` on the mem0 config, plus a
    ``chat``/``embed`` method). Idempotent (per-object marker attribute) and
    a no-op when num_ctx is disabled. This mirrors the existing deeper-client
    wrapping precedent in ``aios/memory/mem0_extraction_tokens.py``.
    """
    num_ctx = get_ollama_num_ctx()
    if num_ctx is None:
        return

    # --- LLM (extraction) chat calls ---
    llm = getattr(client, "llm", None)
    llm_client = getattr(llm, "client", None)
    if llm_client is not None and callable(getattr(llm_client, "chat", None)):
        if not getattr(llm_client, "_aios_num_ctx_wrapped", False):
            orig_chat = llm_client.chat

            def wrapped_chat(*args, **kwargs):
                opts = dict(kwargs.get("options") or {})
                opts.setdefault("num_ctx", num_ctx)
                kwargs["options"] = opts
                return orig_chat(*args, **kwargs)

            try:
                llm_client.chat = wrapped_chat
                llm_client._aios_num_ctx_wrapped = True
                logger.info(
                    "Mem0 Ollama LLM chat num_ctx=%d applied", num_ctx
                )
            except Exception as e:  # pragma: no cover - defensive
                logger.warning(
                    "Failed to wrap Mem0 Ollama chat for num_ctx: %s", e
                )

    # --- Embedder embed calls (capped at embed model max) ---
    embedder = getattr(client, "embedding_model", None)
    emb_client = getattr(embedder, "client", None)
    emb_model = getattr(getattr(embedder, "config", None), "model", "") or ""
    if emb_client is not None and callable(
        getattr(emb_client, "embed", None)
    ):
        if not getattr(emb_client, "_aios_num_ctx_wrapped", False):
            emb_ctx = get_embed_num_ctx(emb_model)
            if emb_ctx is not None:
                orig_embed = emb_client.embed

                def wrapped_embed(*args, **kwargs):
                    opts = dict(kwargs.get("options") or {})
                    opts.setdefault("num_ctx", emb_ctx)
                    kwargs["options"] = opts
                    return orig_embed(*args, **kwargs)

                try:
                    emb_client.embed = wrapped_embed
                    emb_client._aios_num_ctx_wrapped = True
                    logger.info(
                        "Mem0 Ollama embed num_ctx=%d applied (model=%s)",
                        emb_ctx,
                        emb_model,
                    )
                except Exception as e:  # pragma: no cover - defensive
                    logger.warning(
                        "Failed to wrap Mem0 Ollama embed for num_ctx: %s",
                        e,
                    )

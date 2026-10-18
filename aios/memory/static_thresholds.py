"""
Static (fixed) threshold lookup for AIOS memory gating.

This module is the non-learning counterpart to ``policy.py``'s LinUCB
bandits. Given a ``memory.static_thresholds.<gate>`` config block and a
``(llm_core, task_type)`` context, it resolves the fixed threshold to
use for that gate — an exact-match override if one is configured,
otherwise the mandatory ``default``.

Two config forms are accepted (see ``config.yaml`` /
``memory-providers.md``):

* **Scalar shorthand** — a bare float, e.g. ``novelty_threshold: 0.7``.
  Normalizes to ``{"default": 0.7, "overrides": {}}``.
* **Table form** — a mandatory ``default`` plus an ``overrides`` list of
  ``{llm_core, task_type, value}`` entries, e.g.::

      novelty_threshold:
        default: 0.7
        overrides:
          - {llm_core: "qwen2.5:7b", task_type: "profile", value: 0.8}

  Normalizes to ``{"default": 0.7, "overrides": {("qwen2.5:7b",
  "profile"): 0.8}}``.

An override entry may also carry ``memory_type`` (Subtask 16), e.g.
``{llm_core: "gpt-4o", memory_type: "conversation", value: 1.01}``. It
matches a decision about a memory of that type: the write's type on the
novelty gate, each candidate's type on the similarity gate (the caller
passes ``memory_type``). Entries with a ``memory_type`` are kept apart
in ``type_overrides`` so a config without them normalizes and resolves
exactly as before. Resolution precedence, most specific first, is in
``resolve_threshold``.

The lookup is **pure and stateless** — it reads no ``MemoryManager`` or
``_latest_llm_core`` state — so one function serves all three gates and
is independently testable.
"""
from __future__ import annotations

from numbers import Real
from typing import Any, Dict, Optional, Tuple


class StaticThresholdConfigError(ValueError):
    """Raised when a ``static_thresholds.<gate>`` block is malformed.

    The most common cause is a table-form block missing the mandatory
    ``default`` key. Raised rather than silently substituting an
    arbitrary fallback, so a misconfiguration fails loudly at
    normalization time instead of skewing gating decisions.
    """


# Internal normalized shape:
#   {"default": float,
#    "overrides": Dict[(llm_core, task_type), float],
#    "type_overrides": Dict[(llm_core, task_type, memory_type), float]}
# task_type is None for a wildcard entry (no task_type given).
NormalizedThresholds = Dict[str, Any]


def _coerce_float(value: Any, context: str) -> float:
    """Coerce *value* to ``float`` or raise a config error.

    ``bool`` is rejected explicitly: in Python ``bool`` is a subclass of
    ``int``, so ``True``/``False`` would otherwise pass as ``1.0``/``0.0``
    and mask a config typo.

    Args:
        value: The raw config value.
        context: Human-readable location for the error message.

    Returns:
        The value as a ``float``.

    Raises:
        StaticThresholdConfigError: If *value* is not a real number.
    """
    if isinstance(value, bool) or not isinstance(value, Real):
        raise StaticThresholdConfigError(
            f"{context}: expected a number, got "
            f"{type(value).__name__} ({value!r})"
        )
    return float(value)


def normalize_gate_config(gate_config: Any) -> NormalizedThresholds:
    """Normalize either config form into one internal shape.

    Args:
        gate_config: Either a bare scalar (scalar shorthand) or a dict
            with a mandatory ``default`` and optional ``overrides`` list
            (table form).

    Returns:
        ``{"default": float, "overrides": {(llm_core, task_type):
        float}, "type_overrides": {(llm_core, task_type, memory_type):
        float}}`` (``type_overrides`` holds the entries that name a
        ``memory_type``; empty for configs without one).

    Raises:
        StaticThresholdConfigError: If the table form is missing
            ``default``, or any value is non-numeric, or an override
            entry is malformed.
    """
    # --- Scalar shorthand: a bare number ---
    if isinstance(gate_config, bool) or isinstance(gate_config, Real):
        return {
            "default": _coerce_float(gate_config, "static threshold"),
            "overrides": {},
            "type_overrides": {},
        }

    # --- Table form: a dict with default (+ optional overrides) ---
    if not isinstance(gate_config, dict):
        raise StaticThresholdConfigError(
            "static threshold config must be a number (scalar form) "
            "or a mapping with a 'default' (table form); got "
            f"{type(gate_config).__name__}"
        )

    if "default" not in gate_config:
        raise StaticThresholdConfigError(
            "static threshold table form is missing the mandatory "
            "'default' key"
        )

    default = _coerce_float(gate_config["default"], "default")

    # Keys are (llm_core, task_type); task_type is None for a
    # wildcard-on-llm_core override entry.
    overrides: Dict[Tuple[str, Optional[str]], float] = {}
    type_overrides: Dict[Tuple[str, Optional[str], str], float] = {}
    # Only an absent key or an explicit None means "no overrides". A
    # present-but-wrong-type value (e.g. a dict) must error rather than
    # be silently coerced to an empty list — otherwise an empty dict
    # ``{}`` (falsy) would sneak past the type check below.
    raw_overrides = gate_config.get("overrides")
    if raw_overrides is None:
        raw_overrides = []
    if not isinstance(raw_overrides, (list, tuple)):
        raise StaticThresholdConfigError(
            "'overrides' must be a list of "
            "{llm_core, task_type, value} entries; got "
            f"{type(raw_overrides).__name__}"
        )

    for i, entry in enumerate(raw_overrides):
        if not isinstance(entry, dict):
            raise StaticThresholdConfigError(
                f"overrides[{i}] must be a mapping with keys "
                "llm_core, value (task_type optional)"
            )
        # llm_core and value stay mandatory; task_type is optional. A
        # missing key or an explicit None both mean "wildcard on
        # llm_core alone" and normalize to task_type = None internally.
        missing = [
            k for k in ("llm_core", "value")
            if k not in entry
        ]
        if missing:
            raise StaticThresholdConfigError(
                f"overrides[{i}] is missing key(s): "
                f"{', '.join(missing)}"
            )
        llm_core = entry["llm_core"]
        if not isinstance(llm_core, str) or not llm_core:
            raise StaticThresholdConfigError(
                f"overrides[{i}].llm_core must be a non-empty string"
            )
        # task_type: None denotes a wildcard-on-llm_core entry.
        raw_task_type = entry.get("task_type")
        task_type = None if raw_task_type is None else str(raw_task_type)
        value = _coerce_float(entry["value"], f"overrides[{i}].value")
        raw_memory_type = entry.get("memory_type")
        if raw_memory_type is None:
            overrides[(llm_core, task_type)] = value
        else:
            if not isinstance(raw_memory_type, str) or not raw_memory_type:
                raise StaticThresholdConfigError(
                    f"overrides[{i}].memory_type must be a non-empty "
                    "string"
                )
            type_overrides[(llm_core, task_type, raw_memory_type)] = value

    return {"default": default, "overrides": overrides,
            "type_overrides": type_overrides}


def has_memory_type_overrides(gate_config: Any, llm_core: str) -> bool:
    """Whether *gate_config* names a ``memory_type`` for *llm_core*.

    The similarity gate uses this to skip per-candidate resolution (and
    keep the single-threshold path byte-identical) when no entry could
    give a candidate a different threshold.
    """
    normalized = normalize_gate_config(gate_config)
    return any(k[0] == str(llm_core) for k in normalized["type_overrides"])


def resolve_threshold(
    gate_config: Any,
    llm_core: str,
    task_type: str,
    memory_type: Optional[str] = None,
) -> float:
    """Resolve the fixed threshold for a gate under a context.

    Pure and stateless: normalizes *gate_config*, then resolves the
    threshold using the following precedence, highest to lowest (the
    most specific matching entry wins):

    0. **Task type and memory type** — an entry naming ``llm_core``,
       ``task_type`` AND ``memory_type`` (only when *memory_type* is
       given).
    0b. **Memory type** — an entry naming ``llm_core`` and
       ``memory_type`` but no ``task_type`` (only when *memory_type* is
       given). Ranked above the task-type match because it is what
       the gate decides about: on the novelty gate ``task_type`` IS the
       write's memory type, so the two never disagree there; on the
       retrieve gates ``task_type`` is ``""`` and a ``memory_type``
       entry is the only per-type key.
    1. **Exact match** — an override keyed on ``(llm_core, task_type)``.
    2. **Wildcard** — an override keyed on ``(llm_core, None)``, which
       matches any ``task_type`` for that ``llm_core`` (see
       ``normalize_gate_config`` for how a ``task_type``-less/``null``
       override entry becomes a ``None`` sentinel key).
    3. **Default** — the block's mandatory ``default``, on no match.

    The wildcard key stays the Python ``None`` sentinel and is never
    string-coerced, so sentinel-style calls like ``("unknown", "")``
    are unaffected: they still take the exact-match step, then the
    ``(llm_core, None)`` wildcard step, then ``default`` — a
    ``task_type`` of ``""`` never collides with the ``None`` wildcard.

    Args:
        gate_config: A ``static_thresholds.<gate>`` block in either the
            scalar-shorthand or default+overrides table form.
        llm_core: The agent's LLM model string (e.g. ``"qwen2.5:7b"``);
            ``"unknown"`` when not synced.
        task_type: The task/memory type (e.g. ``"profile"``); ``""``
            when absent.
        memory_type: The type of the memory being decided about (the
            write's type, or one retrieval candidate's), or ``None``.
            Only ``memory_type`` override entries read it.

    Returns:
        The resolved threshold as a ``float``.

    Raises:
        StaticThresholdConfigError: If *gate_config* is malformed (see
            ``normalize_gate_config``).
    """
    normalized = normalize_gate_config(gate_config)
    overrides = normalized["overrides"]
    llm_core = str(llm_core)
    if memory_type:
        type_overrides = normalized["type_overrides"]
        # 0. llm_core + task_type + memory_type.
        both = type_overrides.get((llm_core, str(task_type), memory_type))
        if both is not None:
            return both
        # 0b. llm_core + memory_type (any task_type).
        typed = type_overrides.get((llm_core, None, memory_type))
        if typed is not None:
            return typed
    # 1. Exact match (unchanged from the pre-wildcard behavior).
    exact = overrides.get((llm_core, str(task_type)))
    if exact is not None:
        return exact
    # 2. Wildcard on llm_core alone. The key is the None sentinel, not
    # the string "None", to match what normalize_gate_config stored.
    wildcard = overrides.get((llm_core, None))
    if wildcard is not None:
        return wildcard
    # 3. Fall back to the mandatory default.
    return normalized["default"]

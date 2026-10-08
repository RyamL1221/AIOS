"""Fact typing for memory writes (Subtask 12) — observation only.

Labels each write with WHAT it changes relative to the nearest existing
memory, so later subtasks can learn write-gate boundaries per fact type
instead of one threshold for everything. Nothing here influences a gate
decision; the label is recorded on the episode ``write`` event and on
shadow rows.

``type_write(memory_type, text, nearest_text)`` returns
``(fact_type, fields_changed)``:

* ``profile`` / ``task_context`` writes are JSON objects. Both texts are
  parsed and compared field by field; ``fields_changed`` is the sorted
  list of keys whose NORMALIZED values differ (strings trimmed and
  casefolded; lists compared as sets of normalized items; a key present
  on one side only counts as changed). Then::

      <memory_type>:new        no nearest memory to compare against
      <memory_type>:unchanged  nothing changed
      <memory_type>:<field>    exactly one field changed
      <memory_type>:multi      more than one field changed

* ``conversation``, any other memory type, and any text that is not a
  JSON object: ``fact_type = memory_type`` and ``fields_changed = []``.

Keys are NOT aliased. Saved profile writes use both ``user_name`` and
``name`` for the same field; a write that differs from its nearest only
in that spelling is typed ``profile:multi`` (both keys changed), and
:func:`key_alias_mismatch` reports it so the frequency can be measured.

Pure: no I/O, no model, no provider call.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple

# Memory types whose content is a JSON object and is typed per field.
STRUCTURED_MEMORY_TYPES = ("profile", "task_context")

# fact_type for a write that carries no memory_type.
UNKNOWN_MEMORY_TYPE = "unknown"

SUFFIX_NEW = "new"
SUFFIX_UNCHANGED = "unchanged"
SUFFIX_MULTI = "multi"

# Key spellings observed for the same profile field (recorded, never
# merged): a pair counts as an alias mismatch when one text has only the
# first and the other has only the second.
KNOWN_KEY_ALIASES = (("user_name", "name"),)


def parse_object(text: Optional[str]) -> Optional[Dict[str, Any]]:
    """``text`` parsed as a JSON object, or ``None`` if it is not one."""
    if not isinstance(text, str) or not text.strip():
        return None
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    return data if isinstance(data, dict) else None


def _norm(value: Any) -> Any:
    """Normalize a field value for comparison (hashable result)."""
    if isinstance(value, str):
        return value.strip().casefold()
    if isinstance(value, (list, tuple, set)):
        return frozenset(_norm(v) for v in value)
    if isinstance(value, dict):
        return tuple(sorted((str(k), _norm(v)) for k, v in value.items()))
    return value


def changed_fields(new: Dict[str, Any], old: Dict[str, Any]) -> List[str]:
    """Sorted keys whose normalized values differ between two objects
    (a key present on one side only counts as changed)."""
    missing = object()
    return sorted(
        str(key) for key in set(new) | set(old)
        if key not in new or key not in old
        or _norm(new.get(key, missing)) != _norm(old.get(key, missing))
    )


def same_content(new_text: Optional[str], old_text: Optional[str]) -> bool:
    """Whether an update would change nothing (Subtask 13).

    Two JSON objects are the same when no field differs
    (``changed_fields``: strings trimmed and casefolded, lists as sets).
    Anything else is compared as trimmed text.
    """
    new, old = parse_object(new_text), parse_object(old_text)
    if new is not None and old is not None:
        return not changed_fields(new, old)
    return (new_text or "").strip() == (old_text or "").strip()


def type_write(
    memory_type: Optional[str],
    text: Optional[str],
    nearest_text: Optional[str],
) -> Tuple[str, List[str]]:
    """Type one write against its nearest existing memory.

    Args:
        memory_type: the write's ``memory_type`` metadata.
        text: the candidate content.
        nearest_text: the nearest existing memory's content, or ``None``
            when there is none.

    Returns:
        ``(fact_type, fields_changed)`` — see the module docstring.
    """
    mtype = memory_type or UNKNOWN_MEMORY_TYPE
    if mtype not in STRUCTURED_MEMORY_TYPES:
        return mtype, []
    new = parse_object(text)
    if new is None:
        return mtype, []
    old = parse_object(nearest_text)
    if old is None:
        # No nearest memory, or one that is not a comparable object.
        return f"{mtype}:{SUFFIX_NEW}", []
    fields = changed_fields(new, old)
    if not fields:
        return f"{mtype}:{SUFFIX_UNCHANGED}", fields
    if len(fields) == 1:
        return f"{mtype}:{fields[0]}", fields
    return f"{mtype}:{SUFFIX_MULTI}", fields


def key_alias_mismatch(
    text: Optional[str], nearest_text: Optional[str]
) -> List[Tuple[str, str]]:
    """Alias pairs spelled differently in the two texts: one side has
    only ``a``, the other only ``b``. Empty when either text is not a
    JSON object."""
    new, old = parse_object(text), parse_object(nearest_text)
    if new is None or old is None:
        return []
    out = []
    for a, b in KNOWN_KEY_ALIASES:
        new_only_a = a in new and b not in new
        new_only_b = b in new and a not in new
        old_only_a = a in old and b not in old
        old_only_b = b in old and a not in old
        if (new_only_a and old_only_b) or (new_only_b and old_only_a):
            out.append((a, b))
    return out

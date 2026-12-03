"""
Complete deletion and supersession (docs/DELETION_AND_SUPERSESSION.md).

- ``forget_fact`` forgets one fact of a user: it records the tombstone
  first, then deletes every row of the slot and every carrier of its
  forms, of any agent, and scrubs the provider's history.
- ``after_write`` is what a write or an update does next for the user:
  a restatement lifts its value's tombstone, every carrier of a
  tombstoned form is swept, and, unless the write stored nothing or was
  swept, a later statement retires the earlier rows of its slot.

Both act on the provider directly, across owners: a forget and a
supersession are the user's, not an agent's (Decision 1).
``MemoryPipeline`` calls them inside its barrier hold, so a retrieval
accepted after a forget or a write sees their result.
"""
import logging
from typing import Any, Dict, List, Optional, Tuple

from ..providers.base import Candidate, MemoryProvider
from .matching import normalize
from .settings import PipelineSettings
from .tombstones import TombstoneStore, carried_form, statement_forms
from .visibility import Visibility

logger = logging.getLogger(__name__)

# A listing's size: more rows than any user's store holds, so a listing
# is complete. One that reaches it fails rather than act on part of the
# store.
LIST_TOP_K = 10_000

# Why a forget deleted a row.
REASON_FACT_KEY = "fact_key"
REASON_VALUE = "value"
REASON_ALIAS = "alias"
# A row the provider's history scrub deleted with an entity a form names
# (Graphiti: the facts still attached to it, which carried no form).
REASON_ENTITY = "entity"
# A row the provider's history scrub deleted because its derived text
# carried a form (A-MEM: a note's context, keywords or tags, or its
# Chroma copy). A detached row names its reason; ``entity`` by default.
REASON_DERIVED = "derived"
DETACHED = "detached"

# The supersession marks: set only by the library, never by an agent.
MARKS = ("superseded_by", "superseded_session")


class ListingLimitError(RuntimeError):
    """A partition listing reached ``LIST_TOP_K``: it may be partial."""


def partition(provider: MemoryProvider, scope: str) -> List[Candidate]:
    """Every row in the user's partition, of every agent, in storage
    order. Raises ``ListingLimitError`` on a listing that may be
    partial."""
    found = provider.list(scope, LIST_TOP_K)
    if len(found) >= LIST_TOP_K:
        raise ListingLimitError(
            f"the listing of {scope!r} reached its limit ({LIST_TOP_K})"
        )
    return [
        row for row in found
        if (row.metadata or {}).get("user_id", "") == scope
    ]


def _merge_value(
    values: Dict[str, Tuple[str, List[str]]], value: str, aliases
) -> str:
    """Add ``(value, aliases)`` to ``values``, keyed by the normalized
    value, keeping the first spelling and every alias once."""
    key = normalize(value)
    old_value, old_aliases = values.get(key, (value, []))
    values[key] = (
        old_value, list(dict.fromkeys([*old_aliases, *aliases])),
    )
    return key


def forget_fact(
    provider: MemoryProvider,
    tombstones: TombstoneStore,
    scope: str,
    agent_name: str,
    fact_key: str,
    forget_scope: str = "user",
) -> Dict[str, Any]:
    """Forget ``fact_key`` for the user ``scope``; returns the report.

    The fact's values are the ``structured`` values and
    ``value_aliases`` of every row of the slot, of any agent, and those
    of any tombstone the slot already has. They are tombstoned before
    any delete, so a forget that fails partway still guards every read.
    Every row of the slot and every carrier of a form is then deleted,
    whoever owns it, and the provider's history is scrubbed.

    The report names ids and owners, never another agent's text
    (Decision 1): ``values`` holds only the values the caller may read.

    ``forget_scope`` is the ablation switch (docs/ABLATION.md):
    ``"writer"`` keeps only the rows ``agent_name`` owns (the slot's,
    and its own carriers of the values those rows state), records no
    tombstone and scrubs only the rows it deleted; ``"none"`` deletes
    and records nothing. Either report names the scope
    (``forget_scope``); the full kernel's has no such key.
    """
    rows = partition(provider, scope)
    listed = len(rows)
    if forget_scope == "none":
        logger.info(
            "forget: agent=%s user_id=%s fact_key=%s: deleted nothing "
            "(ablation forget_scope: none)", agent_name, scope, fact_key,
        )
        return {
            "user_id": scope, "fact_key": fact_key,
            "requested_by": agent_name, "listed": listed,
            "values_count": 0, "forms_count": 0, "values": [],
            "deleted": [], "not_found": [],
            "scrubbed": {"messages": 0, "history": 0},
            "forget_scope": forget_scope,
        }
    writer_only = forget_scope == "writer"
    if writer_only:
        rows = [row for row in rows
                if Visibility.can_write(agent_name, row.metadata)]
    values: Dict[str, Tuple[str, List[str]]] = {}
    # The spelling of each value as a row the caller may read states
    # it: another agent's private row may spell the same value its own
    # way, and the report never repeats another agent's text.
    readable: Dict[str, str] = {}
    events: List[str] = []
    for row in rows:
        metadata = row.metadata or {}
        if metadata.get("fact_key") != fact_key:
            continue
        if metadata.get("provenance_event"):
            events.append(str(metadata["provenance_event"]))
        stated = statement_forms(metadata)
        if stated is None:
            continue
        key = _merge_value(values, *stated)
        if Visibility.can_read(agent_name, metadata):
            readable.setdefault(key, stated[0])
    for tombstone in ([] if writer_only else tombstones.entries(scope)):
        if tombstone.fact_key == fact_key:
            _merge_value(values, tombstone.value, tombstone.aliases)
            events.extend(tombstone.events)

    if values and not writer_only:
        tombstones.record(
            scope, fact_key, values.values(), events,
            requested_by=agent_name,
        )
    # Values first, so a row that carries a value is counted by it.
    forms = [value for value, _ in values.values()]
    forms += [a for _, aliases in values.values() for a in aliases]
    value_keys = set(values)

    deleted: List[Dict[str, str]] = []
    not_found: List[str] = []
    for row in rows:
        metadata = row.metadata or {}
        if metadata.get("fact_key") == fact_key:
            reason = REASON_FACT_KEY
        else:
            form = carried_form(row.content, metadata, forms)
            if form is None:
                continue
            reason = (
                REASON_VALUE if normalize(form) in value_keys
                else REASON_ALIAS
            )
        owner_user = metadata.get("user_id") or scope
        if provider.delete(row.memory_id, owner_user):
            deleted.append({
                "memory_id": row.memory_id,
                "owner_agent": metadata.get("owner_agent", ""),
                "reason": reason,
            })
        else:
            # Listed a moment ago, gone now: deleted by another request.
            # A provider raises on a failed read, so this is no error,
            # but it is reported and its history is scrubbed as a
            # deleted row's.
            not_found.append(row.memory_id)
            logger.warning(
                "forget: user_id=%s fact_key=%s: memory %s was listed "
                "but was gone when deleted", scope, fact_key,
                row.memory_id,
            )

    if values and not writer_only:
        # A write that committed between the listing and the tombstone
        # read no tombstone in its own sweep: list again, now that the
        # tombstone is recorded, and delete what the first listing
        # lacked (Subtask 20b, G13). A write that commits after this
        # listing reads the tombstone and sweeps itself.
        first = {row.memory_id for row in rows}
        late = [row for row in partition(provider, scope)
                if row.memory_id not in first]
        for row in late:
            metadata = row.metadata or {}
            if metadata.get("fact_key") == fact_key:
                reason = REASON_FACT_KEY
            else:
                form = carried_form(row.content, metadata, forms)
                if form is None:
                    continue
                reason = (
                    REASON_VALUE if normalize(form) in value_keys
                    else REASON_ALIAS
                )
            if provider.delete(row.memory_id,
                               metadata.get("user_id") or scope):
                deleted.append({
                    "memory_id": row.memory_id,
                    "owner_agent": metadata.get("owner_agent", ""),
                    "reason": reason,
                })
        rows = rows + late

    gone = {entry["memory_id"] for entry in deleted} | set(not_found)
    if writer_only:
        # Only the records of the rows it deleted: no other agent's.
        scrubbed, detached = _scrub(provider, scope, [], sorted(gone), [])
    else:
        kept = [row.memory_id for row in rows if row.memory_id not in gone]
        scrubbed, detached = _scrub(
            provider, scope, forms, sorted(gone), kept
        )
    deleted.extend(detached)
    logger.info(
        "forget: agent=%s user_id=%s fact_key=%s values=%d forms=%d "
        "deleted=%d scrubbed=%s",
        agent_name, scope, fact_key, len(values), len(forms),
        len(deleted), scrubbed,
    )
    report = {
        "user_id": scope,
        "fact_key": fact_key,
        "requested_by": agent_name,
        "listed": listed,
        "values_count": len(values),
        "forms_count": len(forms),
        "values": sorted(readable.values()),
        "deleted": deleted,
        "not_found": not_found,
        "scrubbed": scrubbed,
    }
    if writer_only:  # the full kernel's report is unchanged
        report["forget_scope"] = forget_scope
    return report


def _scrub(
    provider: MemoryProvider,
    scope: str,
    forms: List[str],
    gone: List[str],
    kept: List[str],
) -> tuple:
    """The provider's history scrub: ``(counts, detached)``, the counts
    it reports and the rows it deleted besides (``{memory_id,
    owner_agent, reason}``; Graphiti: with an entity a form names,
    reason ``entity``; A-MEM: whose derived text carried a form, reason
    ``derived``), which no listing showed as carriers, so the forget and
    the sweep report them."""
    counts = dict(provider.scrub_history(scope, forms, gone, kept) or {})
    detached = [
        {"memory_id": str(entry["memory_id"]),
         "owner_agent": entry.get("owner_agent", ""),
         "reason": entry.get("reason") or REASON_ENTITY}
        for entry in counts.pop(DETACHED, None) or []
    ]
    return counts, detached


def _supersede(
    provider: MemoryProvider,
    scope: str,
    metadata: Dict[str, Any],
    rows: List[Candidate],
) -> List[str]:
    """Mark the earlier rows of the write's slot retired; their ids.

    ``after_write`` calls it only for a write that kept a row of its
    own. The rows of the write's own ``provenance_event`` are not
    retired, and a row already marked keeps its mark."""
    fact_key = metadata.get("fact_key")
    event = metadata.get("provenance_event")
    marks: Dict[str, Any] = {"superseded_by": event}
    if metadata.get("session") is not None:
        marks["superseded_session"] = metadata["session"]
    retired: List[Tuple[str, str]] = []
    try:
        for row in rows:
            row_metadata = row.metadata or {}
            if (
                row_metadata.get("fact_key") != fact_key
                or row_metadata.get("provenance_event") == event
                or row_metadata.get("superseded_by")
            ):
                continue
            owner_user = row_metadata.get("user_id") or scope
            if provider.update_metadata(row.memory_id, owner_user, marks):
                retired.append((row.memory_id, owner_user))
    except Exception:
        # All or nothing: a write that fails is removed (the caller
        # deletes its rows), so no earlier row may stay retired by it
        # (Subtask 20b, G20). An empty mark is no mark.
        for memory_id, owner_user in retired:
            try:
                provider.update_metadata(memory_id, owner_user, {
                    "superseded_by": "", "superseded_session": "",
                })
            except Exception:
                logger.warning(
                    "supersession: could not clear the mark on %s after "
                    "a failed write", memory_id, exc_info=True,
                )
        raise
    return [memory_id for memory_id, _ in retired]


def after_write(
    provider: MemoryProvider,
    tombstones: Optional[TombstoneStore],
    settings: PipelineSettings,
    scope: str,
    metadata: Optional[Dict[str, Any]],
    *,
    memory_id: Optional[str] = None,
    note_id: Optional[str] = None,
    supersede: bool = True,
) -> Dict[str, Any]:
    """What a successful write (or, with ``supersede`` False, an update)
    of a note with ``metadata`` does next for the user ``scope``.

    The write's own rows are the listed rows that carry its note's id
    (``memory_note_id``; with extraction, Mem0 may store several, each
    with the note's metadata), else the row ``memory_id`` names.

    1. A restatement (a write of a tombstoned slot whose ``structured``
       value is the value or an alias, from a new statement: its
       ``provenance_event`` is set and is not one of the slot's
       forgotten statements) lifts that value's tombstone.
    2. Every carrier of a remaining tombstoned form is deleted
       (``swept``), whoever wrote it, and the history is scrubbed. The
       write is ``suppressed`` when it had own rows and all were swept;
       ``kept_own`` lists, in storage order, its own rows still stored.
    3. With ``supersession: exclude``, a write with a ``fact_key`` and a
       ``provenance_event`` that kept a row of its own retires the
       earlier rows of its slot (``retired``): one that stored nothing,
       or was suppressed, retires nothing.

    When step 2 or 3 raises, the tombstones step 1 lifted are restored
    before the failure is raised: the caller deletes the write's rows,
    and a write that stores nothing lifts nothing.
    """
    outcome: Dict[str, Any] = {
        "swept": [], "retired": [], "lifted": [], "suppressed": False,
        "kept_own": [memory_id] if memory_id else [],
    }
    metadata = metadata or {}
    fact_key = metadata.get("fact_key")
    event = metadata.get("provenance_event")
    lifted: List[Any] = []
    if tombstones is not None and fact_key:
        stated = statement_forms(metadata)
        before = [t for t in tombstones.entries(scope)
                  if t.fact_key == fact_key] if stated is not None else []
        values = tombstones.lift(
            scope, fact_key, stated[0], event=event,
        ) if stated is not None else []
        if values:
            # The write's own value, not the tombstone's spelling of it,
            # which may come from another agent's private row.
            outcome["lifted"] = [stated[0]]
            lifted = [t for t in before if t.value in values]
    try:
        return _sweep_and_mark(provider, tombstones, settings, scope,
                               metadata, outcome, memory_id=memory_id,
                               note_id=note_id, supersede=supersede)
    except Exception:
        # A write whose follow-up failed stores nothing (G20), so it
        # lifts nothing either: its lift is undone before the failure
        # is raised.
        if lifted:
            tombstones.restore(lifted)
            logger.warning(
                "after_write: user_id=%s restored the tombstones of %s "
                "lifted by a write whose follow-up failed (event %s)",
                scope, fact_key, event,
            )
        raise


def _sweep_and_mark(
    provider: MemoryProvider,
    tombstones: Optional[TombstoneStore],
    settings: PipelineSettings,
    scope: str,
    metadata: Dict[str, Any],
    outcome: Dict[str, Any],
    *,
    memory_id: Optional[str],
    note_id: Optional[str],
    supersede: bool,
) -> Dict[str, Any]:
    """Steps 2 and 3 of ``after_write``."""
    fact_key = metadata.get("fact_key")
    event = metadata.get("provenance_event")
    forms = tombstones.forms(scope) if tombstones is not None else []
    marking = bool(
        supersede and settings.effective_supersession == "exclude"
        and fact_key and event
    )
    if not forms and not marking:
        return outcome

    rows = partition(provider, scope)
    own = {
        row.memory_id for row in rows
        if note_id and (row.metadata or {}).get("memory_note_id") == note_id
    } or {row.memory_id for row in rows if memory_id and row.memory_id
          == memory_id}
    swept: List[Dict[str, str]] = []
    gone: set = set()
    if forms:
        for row in rows:
            row_metadata = row.metadata or {}
            if carried_form(row.content, row_metadata, forms) is None:
                continue
            if provider.delete(
                row.memory_id, row_metadata.get("user_id") or scope
            ):
                swept.append({
                    "memory_id": row.memory_id,
                    "owner_agent": row_metadata.get("owner_agent", ""),
                })
        gone = {entry["memory_id"] for entry in swept}
        kept = [row.memory_id for row in rows if row.memory_id not in gone]
        outcome["scrubbed"], detached = _scrub(
            provider, scope, forms, sorted(gone), kept,
        )
        swept.extend({"memory_id": entry["memory_id"],
                      "owner_agent": entry["owner_agent"]}
                     for entry in detached)
        gone |= {entry["memory_id"] for entry in detached}
        outcome["suppressed"] = bool(own) and own <= gone
        rows = [row for row in rows if row.memory_id not in gone]
        if swept:
            logger.info(
                "sweep: user_id=%s deleted %d rows carrying a forgotten "
                "value after a write (event %s)",
                scope, len(swept), event,
            )
    outcome["swept"] = swept
    outcome["kept_own"] = [row.memory_id for row in rows if row.memory_id
                           in own]
    if marking and outcome["kept_own"]:
        outcome["retired"] = _supersede(provider, scope, metadata, rows)
    return outcome

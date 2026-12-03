"""Reads, updates and deletes by id stay in the user's partition
(Subtask 20b, gaps G4 and G5; docs/GUARANTEES.md, "Triage").

``MemoryPipeline.locate`` reads one scope (the named user in canonical
form, else the agent's own name) and returns a row only if its stored
``user_id`` is that scope. Before, it trusted the provider's ``get`` and
fell back to the provider's default scope, so a row of another user that
shared a collection, or a row with no ``user_id``, was read, changed or
deleted by id, unguarded.
"""
from typing import Dict, List, Optional

import pytest

from aios.memory.note import MemoryNote
from aios.memory.pipeline.facade import MemoryPipeline
from aios.memory.pipeline.settings import PipelineSettings
from aios.memory.providers.base import Candidate
from aios.memory.providers.in_house import InHouseProvider

AGENT = "profile_agent"


class SharedCollection(InHouseProvider):
    """A provider whose ``get`` ignores the scope, as two Mem0 user ids
    that sanitize to one collection name did (G4): every row is found
    whatever user the request names."""

    def get(self, memory_id: str, user_id: Optional[str]):
        for rows in self._store.values():
            if memory_id in rows:
                return self._copy(rows[memory_id])
        return None


def pipeline(provider=None):
    provider = provider or SharedCollection()
    provider.initialize({})
    return MemoryPipeline(provider, PipelineSettings(), tombstones=None)


def stored(pipe, user, text="Codename Kestrel", owner=AGENT):
    return pipe.write(owner, None, MemoryNote(content=text, metadata={
        "user_id": user, "sharing_policy": "shared",
    }))


def test_a_read_by_id_of_another_users_row_finds_nothing():
    pipe = pipeline()
    theirs = stored(pipe, "alice.smith")
    assert pipe.read(AGENT, "alice.smith", theirs) is not None
    assert pipe.read(AGENT, "alice_smith", theirs) is None
    assert pipe.read("assistant_agent", "alice_smith", theirs) is None


def test_an_update_or_delete_by_id_of_another_users_row_is_refused():
    pipe = pipeline()
    theirs = stored(pipe, "alice.smith")
    assert not pipe.update(AGENT, "alice_smith", theirs, "changed")
    assert not pipe.delete(AGENT, "alice_smith", theirs)
    assert pipe.read(AGENT, "alice.smith", theirs).content == \
        "Codename Kestrel"


def test_a_request_naming_no_user_reads_the_agents_own_scope_only():
    pipe = pipeline()
    own = stored(pipe, AGENT)            # filed under the agent's name
    users = stored(pipe, "alice")
    assert pipe.read(AGENT, None, own) is not None
    assert pipe.read(AGENT, None, users) is None
    assert not pipe.delete(AGENT, None, users)


@pytest.mark.parametrize("store", [InHouseProvider, SharedCollection])
def test_a_row_without_a_user_id_is_never_found_by_id(store):
    # With a provider whose get ignores the scope, the row is returned
    # and only the missing stored user_id keeps it out (fail closed).
    pipe = pipeline(store())
    memory_id = pipe.provider.add(MemoryNote(content="orphan", metadata={
        "owner_agent": AGENT, "sharing_policy": "shared",
    }))
    for user in (None, "alice", AGENT, ""):
        assert pipe.read(AGENT, user, memory_id) is None
        assert not pipe.update(AGENT, user, memory_id, "changed")
        assert not pipe.delete(AGENT, user, memory_id)

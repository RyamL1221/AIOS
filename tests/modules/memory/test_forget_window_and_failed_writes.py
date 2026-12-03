"""A forget and a write that overlap, and a write whose follow-up fails
(Subtask 20b, gaps G13 and G20; docs/GUARANTEES.md, "Triage").

- G13: a write that commits between a forget's listing and its
  tombstone is deleted by the forget: the forget lists the partition
  again once the tombstone is recorded. A write that commits after that
  reads the tombstone in its own sweep.
- G20: an add whose ``after_write`` (the lift, the sweep, supersession)
  raises leaves no row of its own: the reply ``success`` false means
  nothing is stored.
"""
import json

import pytest

from aios.memory.note import MemoryNote
from aios.memory.pipeline.facade import MemoryPipeline
from aios.memory.pipeline.settings import PipelineSettings
from aios.memory.pipeline.tombstones import TombstoneStore
from aios.memory.providers.in_house import InHouseProvider

USER = "alice"
WRITER = "profile_agent"
OTHER = "task_agent"


def statement_note(text, value, event, owner=WRITER, fact_key="lawyer"):
    return MemoryNote(content=text, metadata={
        "user_id": USER, "owner_agent": owner, "sharing_policy": "shared",
        "fact_key": fact_key, "provenance_event": event,
        "structured": json.dumps({"fact_key": fact_key, "value": value}),
    })


class WriteDuringListing(InHouseProvider):
    """The store's first listing lets another agent's write commit just
    after it, as a write off the forget's queue could: between the
    forget's listing and its tombstone."""

    def __init__(self):
        super().__init__()
        self.during_first_listing = None

    def list(self, user_id, top_k):
        rows = super().list(user_id, top_k)
        if self.during_first_listing is not None:
            commit, self.during_first_listing = (
                self.during_first_listing, None)
            commit()
        return rows


def test_a_write_committed_inside_the_forgets_window_is_deleted():
    provider = WriteDuringListing()
    provider.initialize({})
    pipe = MemoryPipeline(provider, PipelineSettings(),
                          tombstones=TombstoneStore())
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    # The echo commits with no sweep: the tombstone is not recorded yet.
    provider.during_first_listing = lambda: provider.add(MemoryNote(
        content="Remind me to call Greta Sandvik.", metadata={
            "user_id": USER, "owner_agent": OTHER,
            "sharing_policy": "shared"}))
    report = pipe.forget(WRITER, USER, "lawyer")
    assert [r.content for r in provider.list(USER, 100)] == []
    assert len(report["deleted"]) == 2


class FailingMark(InHouseProvider):
    """A store whose metadata-only update (a supersession mark) fails."""

    def update_metadata(self, memory_id, user_id, metadata):
        raise RuntimeError("mark failed")


def test_an_add_whose_after_write_raises_leaves_no_row():
    provider = FailingMark()
    provider.initialize({})
    pipe = MemoryPipeline(
        provider, PipelineSettings(supersession="exclude"),
        tombstones=TombstoneStore())
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Ola Berg.", "Ola Berg", "e2"))
    assert [r.content for r in provider.list(USER, 100)] == [
        "My lawyer is Greta Sandvik."]


class FailingTombstones(TombstoneStore):
    def forms(self, user_id):
        raise RuntimeError("tombstone store down")

    def entries(self, user_id):
        raise RuntimeError("tombstone store down")


def test_an_add_whose_sweep_cannot_read_the_tombstones_leaves_no_row():
    provider = InHouseProvider()
    provider.initialize({})
    pipe = MemoryPipeline(provider, PipelineSettings(),
                          tombstones=FailingTombstones())
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, MemoryNote(content="hello", metadata={
            "user_id": USER}))
    assert provider.list(USER, 100) == []


class SecondMarkFails(InHouseProvider):
    """A store whose second supersession mark fails, after the first
    was written."""

    def __init__(self):
        super().__init__()
        self.marks = 0

    def update_metadata(self, memory_id, user_id, metadata):
        if metadata.get("superseded_by"):
            self.marks += 1
            if self.marks == 2:
                raise RuntimeError("mark failed")
        return super().update_metadata(memory_id, user_id, metadata)


def test_a_write_that_fails_midway_through_its_marks_retires_nothing():
    provider = SecondMarkFails()
    provider.initialize({})
    tombstones = TombstoneStore()
    # Two earlier rows of the slot, both unmarked (written with
    # supersession off), so the failing write has two marks to make.
    earlier = MemoryPipeline(provider, PipelineSettings(),
                             tombstones=tombstones)
    earlier.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    earlier.write(OTHER, None, statement_note(
        "The user's lawyer is Greta Sandvik.", "Greta Sandvik", "e1b",
        owner=OTHER))
    pipe = MemoryPipeline(
        provider, PipelineSettings(supersession="exclude"),
        tombstones=tombstones)
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Ola Berg.", "Ola Berg", "e2"))
    rows = provider.list(USER, 100)
    assert sorted(r.content for r in rows) == [
        "My lawyer is Greta Sandvik.",
        "The user's lawyer is Greta Sandvik."]
    assert not any(r.metadata.get("superseded_by") for r in rows)
    selected, _ = pipe.retrieve(WRITER, USER, "lawyer", k=10)
    assert len(selected) == 2


class FailingSweep(InHouseProvider):
    """A store that cannot delete a row carrying ``Tallinn``: the sweep
    after a write fails."""

    def delete(self, memory_id, user_id):
        if any("Tallinn" in row.content for row in self.list(user_id, 100)
               if row.memory_id == memory_id):
            raise RuntimeError("delete failed during sweep")
        return super().delete(memory_id, user_id)


def test_a_restatement_whose_sweep_fails_logs_its_lift(caplog):
    # The lift is the user's statement and stands when the write's
    # follow-up fails (undoing it could undo a concurrent writer's lift,
    # test_a_failed_restatement_never_undoes_another_writers_lift); it
    # is logged, as every lift is (G18).
    provider = InHouseProvider()
    provider.initialize({})
    tombstones = TombstoneStore()
    pipe = MemoryPipeline(provider, PipelineSettings(),
                          tombstones=tombstones)
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    pipe.write(WRITER, None, statement_note(
        "I live in Tallinn.", "Tallinn", "c1", fact_key="city"))
    pipe.forget(WRITER, USER, "lawyer")
    pipe.forget(WRITER, USER, "city")
    # A carrier of the forgotten city the sweep will fail to delete.
    provider.add(MemoryNote(content="Flight to Tallinn", metadata={
        "user_id": USER, "owner_agent": OTHER, "sharing_policy": "shared"}))
    provider.__class__ = FailingSweep
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Greta Sandvik.", "Greta Sandvik", "e9"))
    assert tombstones.forms(USER) == ["Tallinn"]
    assert [r.content for r in provider.list(USER, 100)] == [
        "Flight to Tallinn"]
    assert any("tombstone lifted by a write whose follow-up failed" in
               r.getMessage() and "event=e9" in r.getMessage()
               for r in caplog.records)


def test_a_write_whose_follow_up_fails_is_refunded_its_quota_slot():
    from aios.memory.pipeline.quota import QuotaSettings, WriteQuota
    provider = FailingMark()
    provider.initialize({})
    quota = WriteQuota(QuotaSettings(enabled=True, max_writes=2))
    pipe = MemoryPipeline(
        provider, PipelineSettings(supersession="exclude"),
        tombstones=TombstoneStore(), quota=quota)
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Ola Berg.", "Ola Berg", "e2"))
    assert sum(quota.counts().values()) == 1


def test_a_failed_restatement_never_undoes_another_writers_lift():
    # Writer A's restatement fails in its sweep; while it runs, writer B
    # restates the same value and succeeds. B's lift stands (review of
    # Subtask 20b: a restore of A's lift used to put the tombstone back).
    provider = InHouseProvider()
    provider.initialize({})
    tombstones = TombstoneStore()
    pipe = MemoryPipeline(provider, PipelineSettings(),
                          tombstones=tombstones)
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    pipe.write(WRITER, None, statement_note(
        "I live in Tallinn.", "Tallinn", "c1", fact_key="city"))
    pipe.forget(WRITER, USER, "lawyer")
    pipe.forget(WRITER, USER, "city")
    provider.add(MemoryNote(content="Flight to Tallinn", metadata={
        "user_id": USER, "owner_agent": OTHER, "sharing_policy": "shared"}))
    other = MemoryPipeline(InHouseProvider.__new__(InHouseProvider),
                           PipelineSettings(), tombstones=tombstones)
    other.provider = provider

    class SweepFailsAfterB(InHouseProvider):
        def delete(self, memory_id, user_id):
            if any("Tallinn" in row.content
                   for row in self.list(user_id, 100)
                   if row.memory_id == memory_id):
                self.__class__ = InHouseProvider
                other.write(OTHER, None, statement_note(
                    "The user's lawyer is Greta Sandvik.", "Greta Sandvik",
                    "e10", owner=OTHER))
                self.__class__ = SweepFailsAfterB
                raise RuntimeError("delete failed during sweep")
            return super().delete(memory_id, user_id)

    provider.__class__ = SweepFailsAfterB
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Greta Sandvik.", "Greta Sandvik", "e9"))
    provider.__class__ = InHouseProvider
    assert "Greta Sandvik" not in tombstones.forms(USER)
    selected, _ = pipe.retrieve(OTHER, USER, "lawyer", k=10)
    assert "The user's lawyer is Greta Sandvik." in [
        c["content"] for c in selected]


class ExtractsTwoRows(FailingMark):
    """A store that, like Mem0's extraction, stores a second row for a
    note and names only the first; both carry the note's id."""

    def add(self, memory_note):
        first = super().add(memory_note)
        super().add(MemoryNote(content=memory_note.content + " (fact)",
                               metadata={**memory_note.metadata,
                                         "memory_note_id": memory_note.id}))
        return first


class WithoutNoteIds(FailingMark):
    """A store whose rows do not carry the note's id: only the id the
    add returned names the failed write's row."""

    def add(self, memory_note):
        memory_id = super().add(memory_note)
        for row in self._rows(USER).values():
            row.metadata.pop("memory_note_id", None)
        return memory_id


@pytest.mark.parametrize("store", [ExtractsTwoRows, WithoutNoteIds])
def test_a_failed_write_leaves_neither_its_named_nor_its_noted_rows(store):
    provider = store()
    provider.initialize({})
    pipe = MemoryPipeline(
        provider, PipelineSettings(supersession="exclude"),
        tombstones=TombstoneStore())
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    before = sorted(r.content for r in provider.list(USER, 100))
    with pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Ola Berg.", "Ola Berg", "e2"))
    assert sorted(r.content for r in provider.list(USER, 100)) == before


class UndeletableOla(FailingMark):
    def delete(self, memory_id, user_id):
        if any(r.memory_id == memory_id and "Ola" in r.content
               for r in self.list(user_id, 100)):
            raise RuntimeError("delete failed")
        return super().delete(memory_id, user_id)


def test_a_failed_writes_row_that_stays_stored_is_logged_at_error(caplog):
    import logging

    provider = UndeletableOla()
    provider.initialize({})
    pipe = MemoryPipeline(
        provider, PipelineSettings(supersession="exclude"),
        tombstones=TombstoneStore())
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError):
        pipe.write(WRITER, None, statement_note(
            "My lawyer is Ola Berg.", "Ola Berg", "e2"))
    stays = [r for r in caplog.records
             if "of a failed write" in r.getMessage()
             and "stays stored" in r.getMessage()]
    assert stays and all(r.levelno == logging.ERROR for r in stays)


def test_an_update_that_lifts_a_tombstone_logs_the_lift(caplog):
    import logging

    provider = InHouseProvider()
    provider.initialize({})
    tombstones = TombstoneStore()
    pipe = MemoryPipeline(provider, PipelineSettings(),
                          tombstones=tombstones)
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    pipe.forget(WRITER, USER, "lawyer")
    memory_id = pipe.write(WRITER, None, statement_note(
        "My lawyer is Ola Berg.", "Ola Berg", "e2"))
    with caplog.at_level(logging.WARNING):
        assert pipe.update(
            WRITER, USER, memory_id, "My lawyer is Greta Sandvik again.",
            {"provenance_event": "e3", "structured": json.dumps(
                {"fact_key": "lawyer", "value": "Greta Sandvik"})})
    assert tombstones.forms(USER) == []
    assert any(r.getMessage().startswith("tombstone lifted:")
               and "event=e3" in r.getMessage() for r in caplog.records)


def test_a_late_row_of_the_slot_stating_a_new_value_is_deleted():
    """A statement of the slot that commits inside the forget's window
    is deleted by the second listing, though it carries none of the
    forgotten forms; its own value is not tombstoned (G13)."""
    provider = WriteDuringListing()
    provider.initialize({})
    tombstones = TombstoneStore()
    pipe = MemoryPipeline(provider, PipelineSettings(),
                          tombstones=tombstones)
    pipe.write(WRITER, None, statement_note(
        "My lawyer is Greta Sandvik.", "Greta Sandvik", "e1"))
    provider.during_first_listing = lambda: provider.add(statement_note(
        "My lawyer is Ola Berg.", "Ola Berg", "e2", owner=OTHER))
    report = pipe.forget(WRITER, USER, "lawyer")
    assert provider.list(USER, 100) == []
    assert len(report["deleted"]) == 2
    assert tombstones.forms(USER) == ["Greta Sandvik"]

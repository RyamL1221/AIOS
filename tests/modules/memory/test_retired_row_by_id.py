"""A retired row read by id is flagged, not hidden (Subtask 20b, G19;
docs/GUARANTEES.md, "Triage").

Selection never returns a row a later statement retired. A read by id
(``get_memory``) and the owner's listing do return it, by design (a
writer's revoke finds its own retired rows), with the marks in the
metadata: ``superseded_by`` (the retiring statement's event) and
``superseded_session``. The contract test pins that every provider
returns the marks; this pins the kernel's reply.
"""
from tests.modules.memory.test_forget_kernel import statement
from tests.modules.memory.test_list_and_delete import kernel, request

USER = "alice"
WRITER = "profile_agent"


def test_get_memory_of_a_retired_row_carries_its_marks():
    manager = kernel({"supersession": "exclude"})
    first = request(manager, WRITER, "add_memory",
                    content="My lawyer is Greta Sandvik.", metadata={
                        "user_id": USER, **statement(
                            "lawyer", "Greta Sandvik", event="u0-e1",
                            session=1)})
    later = request(manager, WRITER, "add_memory",
                    content="My lawyer is Ola Berg.", metadata={
                        "user_id": USER, **statement(
                            "lawyer", "Ola Berg", event="u0-e2",
                            session=2)})
    assert later.metadata["retired"] == [first.memory_id]
    reply = request(manager, WRITER, "get_memory",
                    memory_id=first.memory_id, user_id=USER)
    assert reply.success
    assert reply.metadata["superseded_by"] == "u0-e2"
    assert reply.metadata["superseded_session"] == 2
    current = request(manager, WRITER, "get_memory",
                      memory_id=later.memory_id, user_id=USER)
    assert not current.metadata.get("superseded_by")

"""The library's host object (NeurIPS Subtask 22, step 2;
docs/SECOND_RUNTIME.md, "The library move").

The kernel's acceptance rules live in ``aios.memory.pipeline.host``:
``MemoryHost`` holds the composition, the stamp table, session binding,
the arrival snapshot, the mapping of each operation onto the library,
the release of a stamp that never reaches it and the measurement reads'
waits; module functions hold ``consumer_config: honor`` and the
background write. ``MemoryManager`` is a ``MemoryHost`` and calls them;
the LangGraph layer builds one without the kernel.
"""
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from aios.memory.pipeline import (
    MemoryPipeline,
    PipelineSettings,
    UnknownSession,
    WaitOutcome,
)
from aios.memory.pipeline import host as host_module
from aios.memory.pipeline.host import (
    HostQuery,
    HostRequest,
    MemoryHost,
    consumer_pipeline,
    serve_or_release,
    write_in_background,
)
from aios.memory.providers.in_house import InHouseProvider

ROOT = Path(__file__).resolve().parents[3]

# Every rule that moved (M1 to M10's methods): the kernel must inherit
# each, not define its own.
MOVED = [
    "configure", "pipeline_settings", "memory_pipeline", "stamp_request",
    "open_session", "close_session", "bind_session", "bind_chat_user",
    "honored_session", "bind_request", "accept_chat", "arrival_snapshot",
    "canonical_user_id", "canonicalize_request", "serve_request",
    "retrieve_for_agent", "await_writes", "audit_rows", "cost_user",
    "_await_pending_writes", "_own_scope", "_release_stamp", "_serve",
    "_serve_update", "_serve_remove", "_serve_list", "_serve_forget",
    "_register_user_id", "_usage_tag", "_update_user_id",
    "_caller_user_id", "_locate_memory", "_fetch_candidates",
]


class _Slow(InHouseProvider):
    """An in-memory store that commits like a real one, so the barrier
    is not bypassed."""
    synchronous_commit = False


def host(**memory):
    return MemoryHost(_Slow(), dict(memory))


def request(operation, agent="writer", token=None, **params):
    return HostRequest(agent, HostQuery(operation, params),
                       session_token=token)


def write(user, content="likes tea", agent="writer", token=None):
    return request("add_memory", agent, token, content=content,
                   metadata={"user_id": user, "owner_agent": agent,
                             "sharing_policy": "shared"})


@pytest.mark.parametrize("name", MOVED)
def test_the_kernel_inherits_each_moved_rule(name):
    from aios.memory.manager import MemoryManager
    assert issubclass(MemoryManager, MemoryHost)
    assert name in vars(MemoryHost), name
    assert name not in vars(MemoryManager), (
        f"MemoryManager redefines {name}: a second copy of the rule")


def test_the_host_runs_without_the_kernel():
    """A fresh interpreter builds a host, writes, reads and injects, and
    loads no kernel module."""
    code = """
import sys
from aios.memory.pipeline.host import HostQuery, HostRequest, MemoryHost
from aios.memory.providers.in_house import InHouseProvider
h = MemoryHost(InHouseProvider(), {"identity": {"casefold": True}})
w = HostRequest("writer", HostQuery("add_memory", {
    "content": "likes tea", "metadata": {"user_id": "U1",
    "sharing_policy": "shared"}}))
h.stamp_request(w)
assert h.serve_request(w)["success"]
r = HostRequest("reader", HostQuery("retrieve_memory", {
    "content": "tea", "user_id": "u1", "sharing_policy": "shared"}))
h.stamp_request(r)
assert len(h.serve_request(r)["search_results"]) == 1
banned = ("aios.memory.manager", "aios.memory.context_injector",
          "aios.memory.conversation_extractor", "aios.syscall",
          "aios.scheduler", "aios.config", "aios.llm_core", "runtime",
          "cerebrum.memory", "cerebrum.llm")
loaded = sorted(m for m in sys.modules
                if any(m == b or m.startswith(b + ".") for b in banned))
print(loaded)
"""
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]", out.stdout


def test_a_write_and_a_read_are_stamped_under_the_canonical_user():
    h = host(identity={"casefold": True})
    w = write("U1")
    h.stamp_request(w)
    assert w.query.params["metadata"]["user_id"] == "u1"
    assert w.barrier_seq > 0
    r = request("retrieve_memory", "reader", content="tea", user_id="U1")
    h.stamp_request(r)
    assert r.query.params["user_id"] == "u1"
    assert r.barrier_snapshot == w.barrier_seq
    h.serve_request(w)
    assert h.barrier.snapshot("u1") == w.barrier_seq


@pytest.mark.parametrize("operation", [
    "update_memory", "remove_memory",
])
def test_an_update_and_a_delete_acquire_like_a_write(operation):
    h = host()
    r = request(operation, user_id="u1", memory_id="m")
    h.stamp_request(r)
    assert r.barrier_seq > 0 and r.barrier_snapshot == 0


def test_a_request_naming_no_user_is_stamped_in_the_agents_scope():
    h = host(identity={"casefold": True})
    r = request("list_memory", "Writer")
    h.stamp_request(r)
    assert h.barrier.snapshot("writer") == r.barrier_snapshot
    w = request("add_memory", "Writer", content="x", metadata={})
    h.stamp_request(w)
    assert w.barrier_seq == h.barrier.snapshot("writer")


def test_a_forget_without_a_user_is_not_stamped():
    h = host()
    r = request("forget_memory", fact_key="k")
    h.stamp_request(r)
    assert r.barrier_seq == 0


def test_a_session_binds_a_write_to_its_user_and_records_the_claim():
    h = host(identity={"casefold": True,
                       "email_domains": ["users.example"]})
    token = h.open_session("Alice")
    w = write("bob")
    overridden = h.bind_request(w.query, token)
    assert overridden == {"claimed": "bob", "bound": "alice"}
    assert w.query.params["metadata"]["user_id"] == "alice"
    alias = write("alice@users.example")
    assert h.bind_request(alias.query, token) is None


def test_an_unknown_or_closed_token_is_refused():
    h = host()
    token = h.open_session("alice")
    assert h.close_session(token)
    with pytest.raises(UnknownSession):
        h.bind_request(write("alice").query, token)
    with pytest.raises(UnknownSession):
        h.accept_chat("alice", "assistant", "never-opened")


def test_identity_claim_binds_nothing_and_applies_no_rule():
    h = host(identity={"casefold": True}, ablate={"identity": "claim"})
    token = h.open_session("Alice")
    assert h.honored_session(token) is None
    w = write("Bob")
    assert h.bind_request(w.query, token) is None
    assert w.query.params["metadata"]["user_id"] == "Bob"
    user, overridden, _, quota_key = h.accept_chat("Bob", "a", token)
    assert (user, overridden, quota_key) == ("Bob", None, token)


def test_a_chat_is_served_for_its_sessions_user_with_its_arrival_snapshot():
    h = host()
    w = write("alice")
    h.stamp_request(w)
    token = h.open_session("alice")
    user, overridden, snapshot, quota_key = h.accept_chat(
        "mallory", "assistant", token)
    assert user == "alice"
    assert overridden == {"claimed": "mallory", "bound": "alice"}
    assert snapshot == w.barrier_seq
    assert quota_key == token


def test_barrier_off_stamps_but_never_waits():
    h = host(ablate={"barrier": "off"})
    w = write("alice")
    h.stamp_request(w)
    r = request("retrieve_memory", "reader", content="tea",
                user_id="alice")
    h.stamp_request(r)
    assert r.barrier_snapshot == w.barrier_seq
    assert h.barrier.wait_until_drained(
        "alice", r.barrier_snapshot) == WaitOutcome.BYPASSED
    # A measurement read still waits for the write (here: released).
    h.serve_request(w)
    assert h.await_writes("alice") != WaitOutcome.TIMEOUT


def test_an_sdk_search_takes_k_5_unless_it_names_one():
    h = host()
    for i in range(7):
        w = write("alice", f"fact {i}")
        h.stamp_request(w)
        h.serve_request(w)
    for params, count in (({}, 5), ({"k": 7}, 7)):
        r = request("retrieve_memory", "reader", content="fact",
                    user_id="alice", sharing_policy="shared", **params)
        h.stamp_request(r)
        assert len(h.serve_request(r)["search_results"]) == count


def test_a_write_whose_note_cannot_be_built_releases_its_stamp(monkeypatch):
    h = host()
    w = write("alice")
    h.stamp_request(w)

    def broken(params):
        raise ValueError("bad note")
    monkeypatch.setattr(host_module, "note_from_request", broken)
    reply = h.serve_request(w)
    assert reply["success"] is False and "bad note" in reply["error"]
    r = request("retrieve_memory", content="x", user_id="alice")
    h.stamp_request(r)
    assert h.barrier.wait_until_drained(
        "alice", r.barrier_snapshot) != WaitOutcome.TIMEOUT


def test_an_update_without_an_id_is_refused_and_released():
    h = host()
    u = request("update_memory", user_id="alice", content="x")
    h.stamp_request(u)
    reply = h.serve_request(u)
    assert reply == {"success": False,
                     "error": "update_memory needs params.memory_id"}
    assert h.barrier.stats()["pending_by_user"].get("alice", 0) == 0


def test_an_unknown_operation_is_answered():
    h = host()
    reply = h.serve_request(request("teleport_memory"))
    assert reply == {"success": False,
                     "error": "Invalid operation: teleport_memory"}


def test_the_cost_read_canonicalizes_and_waits():
    h = host(identity={"casefold": True})
    w = write("Alice")
    h.stamp_request(w)
    done = []
    t = threading.Timer(0.2, lambda: done.append(h.serve_request(w)))
    t.start()
    uid, outcome = h.cost_user("ALICE")
    assert uid == "alice" and outcome == "DRAINED" and done


def test_consumer_pipeline_takes_the_consumers_settings():
    h = host()
    base = h.memory_pipeline()
    own, k, tokens = consumer_pipeline(
        base, {"k": 2, "relevance_threshold": 0.4,
               "max_memory_tokens": 99}, 5, 1500)
    assert (k, tokens) == (2, 99)
    assert own.settings.relevance_threshold == 0.4
    assert own.barrier is base.barrier and own.quota is base.quota
    with pytest.raises(ValueError):
        consumer_pipeline(base, {"top_k": 1}, 5, 1500)


def test_a_background_write_is_stamped_before_it_returns():
    h = host()
    w = write("alice")
    gate = threading.Event()

    def store(req):
        gate.wait(5)
        return h.serve_request(req)
    thread = write_in_background(h.stamp_request, store,
                                 lambda req: h._release_stamp(
                                     req, "alice"), w)
    assert w.barrier_seq > 0
    assert h.barrier.snapshot("alice") == w.barrier_seq
    gate.set()
    thread.join(5)
    assert h.barrier.stats()["pending_by_user"].get("alice", 0) == 0


def test_a_background_write_that_cannot_start_is_released(monkeypatch):
    h = host()
    w = write("alice")
    released = []

    class Refused(threading.Thread):
        def start(self):
            raise RuntimeError("no thread")
    monkeypatch.setattr(host_module.threading, "Thread", Refused)
    with pytest.raises(RuntimeError):
        write_in_background(h.stamp_request, lambda r: None,
                            released.append, w)
    assert released == [w]


def test_serve_or_release_releases_a_write_that_raises():
    released = []

    def serve(req):
        raise RuntimeError("store down")
    with pytest.raises(RuntimeError):
        serve_or_release(serve, released.append, "req")
    assert released == ["req"]
    assert serve_or_release(lambda r: "ok", released.append, "r2") == "ok"
    assert released == ["req"]


def test_the_host_reports_the_settings_replicated_agents_copy():
    h = host(max_injected_memories=7, supersession="exclude")
    settings = h.pipeline_settings()
    assert isinstance(settings, PipelineSettings)
    assert settings.max_injected_memories == 7
    assert settings.supersession == "exclude"
    assert isinstance(h.memory_pipeline(), MemoryPipeline)


# -- The kernel's request path is the host's (Subtask 22 review) -----------

def _calls_in(function_name: str) -> set:
    """The ``name.attribute`` references in a launch.py function."""
    import ast
    tree = ast.parse((ROOT / "runtime" / "launch.py").read_text())
    node = next(n for n in ast.walk(tree)
                if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
                and n.name == function_name)
    # Calls and references (``off_loop(manager.cost_user, ...)``).
    return {f"{a.value.id}.{a.attr}" for a in ast.walk(node)
            if isinstance(a, ast.Attribute)
            and isinstance(a.value, ast.Name)}


@pytest.mark.parametrize("function, call", [
    ("honored_session", "manager.honored_session"),
    ("bind_memory_request", "manager.bind_request"),
    ("bind_chat_request", "manager.accept_chat"),
    ("get_memory_cost", "manager.cost_user"),
    ("open_session", "manager.open_session"),
])
def test_the_kernels_handlers_call_the_hosts_rules(function, call):
    assert call in _calls_in(function)


def test_the_kernels_syscall_path_stamps_and_serves_through_the_host():
    """``stamp_syscall`` (the executor's stamp) is ``stamp_request``, and
    ``address_request`` serves through ``serve_request``: the calls the
    LangGraph layer makes."""
    from aios.memory.manager import MemoryManager
    from aios.syscall.memory import MemorySyscall
    from cerebrum.memory.apis import MemoryQuery

    seen = []

    class Spy(MemoryManager):
        def stamp_request(self, request):
            seen.append("stamp_request")
            return super().stamp_request(request)

        def serve_request(self, request):
            seen.append("serve_request")
            return super().serve_request(request)

    manager = Spy.__new__(Spy)
    manager._known_user_ids = {}
    from collections import OrderedDict
    manager._known_user_ids = OrderedDict()
    manager.provider = _Slow()
    manager.configure({})
    from aios.memory.pipeline import TombstoneStore
    manager.tombstones = TombstoneStore()
    syscall = MemorySyscall("writer", MemoryQuery(
        operation_type="add_memory",
        params={"content": "x", "metadata": {"user_id": "u"}}))
    manager.stamp_syscall(syscall)
    reply = manager.address_request(syscall)
    assert reply.success and seen == ["stamp_request", "serve_request"]


# -- Mutation survivors pinned (rule 6) --------------------------------

def test_a_background_write_is_stamped_before_its_thread_starts(
        monkeypatch):
    """H05: the thread cannot serve the write before its stamp."""
    h = host()
    w = write("alice")
    at_start = []

    class Recording(threading.Thread):
        def start(self):
            at_start.append(w.barrier_seq)
            super().start()
    monkeypatch.setattr(host_module.threading, "Thread", Recording)
    write_in_background(h.stamp_request, h.serve_request,
                        lambda req: None, w).join(5)
    assert at_start and at_start[0] > 0


def test_a_bound_write_naming_a_user_is_rewritten_too():
    """H13: a write's ``params.user_id``, when it names one, becomes the
    session's user, as its ``metadata.user_id`` does."""
    h = host()
    token = h.open_session("alice")
    w = write("bob")
    w.query.params["user_id"] = "bob"
    h.bind_request(w.query, token)
    assert w.query.params["user_id"] == "alice"


def test_an_alias_of_the_sessions_user_is_no_override_in_a_chat():
    """H14: the claim is canonicalized before it is compared."""
    h = host(identity={"casefold": True,
                       "email_domains": ["users.example"]})
    token = h.open_session("alice")
    user, overridden, _, _ = h.accept_chat("Alice@users.example",
                                           "assistant", token)
    assert (user, overridden) == ("alice", None)

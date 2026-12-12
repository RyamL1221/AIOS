"""The CI test doubles (docs/CI.md): the stub model server, its scripted
replies and embeddings, the network guard, the ``--backend`` option and
CI's kernel config."""
import json
import math
import os
import socket
import subprocess
import sys
import textwrap
import urllib.request
from pathlib import Path

import pytest

from scripts.ci.ci_config import EXAMPLE, ci_config
from tests.ci import scripted
from tests.ci.guard import sitecustomize as guard
from tests.ci.stub_server import digest, generate_messages, serve

AIOS = Path(__file__).resolve().parents[2]
GUARD_DIR = AIOS / "tests" / "ci" / "guard"
# TEST-NET-3 (RFC 5737): never routed, so a missed refusal fails slowly
# but sends nothing.
OUTSIDE = ("203.0.113.7", 80)


@pytest.fixture(scope="module")
def stub():
    server = serve(0)
    yield f"http://127.0.0.1:{server.server_address[1]}", server
    server.shutdown()


def post(base, path, body):
    request = urllib.request.Request(
        base + path, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.read().decode()


def get(base, path):
    with urllib.request.urlopen(base + path, timeout=10) as response:
        return json.loads(response.read())


# --- embeddings -----------------------------------------------------------

def cosine(a, b):
    return sum(x * y for x, y in zip(a, b))


def test_embeddings_are_deterministic_unit_vectors_of_the_pinned_size():
    one = scripted.embed("The user prefers Python and edits in VS Code.")
    assert one == scripted.embed(
        "The user prefers Python and edits in VS Code.")
    assert len(one) == 768
    assert math.isclose(math.sqrt(sum(v * v for v in one)), 1.0,
                        rel_tol=1e-4)
    assert scripted.embed("") == [1.0] + [0.0] * 767


def test_texts_that_share_words_are_closer():
    query = scripted.embed("Which editor does the user prefer")
    near = scripted.embed("The user prefers the Helix editor.")
    far = scripted.embed("A lasagna recipe with ricotta and basil.")
    assert cosine(query, near) > cosine(query, far) + 0.2


# --- scripted replies -----------------------------------------------------

def test_graphiti_gets_one_fact_worded_as_the_write():
    prompt = "<CURRENT_MESSAGE>\nuser: My lawyer is Greta.\n</CURRENT_MESSAGE>"
    reply = json.loads(scripted.reply(
        [{"role": "user", "content": prompt}],
        {"title": "ExtractedEdges", "type": "object"}))
    (edge,) = reply["edges"]
    assert edge["fact"] == "My lawyer is Greta."
    assert edge["source_entity_name"] == "user"


def test_mem0_stores_each_new_message_verbatim():
    from mem0.configs.prompts import (
        ADDITIVE_EXTRACTION_PROMPT, generate_additive_extraction_prompt)
    user = generate_additive_extraction_prompt(
        existing_memories=[], last_k_messages=[],
        new_messages=[{"role": "user", "content": "My cat is Mochi."}])
    reply = json.loads(scripted.reply(
        [{"role": "system", "content": ADDITIVE_EXTRACTION_PROMPT},
         {"role": "user", "content": user}], "json"))
    assert reply == {"memory": [{"id": "0", "text": "My cat is Mochi."}]}


def test_amem_analysis_and_declined_evolution():
    analysis = json.loads(scripted.reply([{"role": "user", "content": (
        "Generate a structured analysis of the following content by:\n"
        "Content for analysis:\nI use Vim and Rust.")}], {"type": "object"}))
    assert analysis["keywords"] == ["Vim", "Rust"]
    assert analysis["context"] == "About: I use Vim and Rust."
    evolution = json.loads(scripted.reply([{"role": "user", "content": (
        "You are an AI memory evolution agent ...")}], {"type": "object"}))
    assert evolution["should_evolve"] is False


def test_a_v1_writer_through_the_kernel_gets_its_fields():
    """The kernel asks for ``json_object`` with no schema, whatever the
    writer sent (Subtask 20c's dry run): the writer's JSON input is
    answered as it is. Other input gets an empty object."""
    given = {"user_name": "Ana", "preferred_tools": ["vim"]}
    ask = [{"role": "system", "content": "Extract the profile."}]
    assert json.loads(scripted.reply(
        ask + [{"role": "user", "content": json.dumps(given)}],
        "json")) == given
    assert scripted.reply(
        ask + [{"role": "user", "content": "I use vim."}], "json") == "{}"


def test_the_assistant_echoes_the_injected_rows():
    reply = scripted.reply([
        {"role": "system", "content": "Memory:\n- I like tea.\n2. Friday"},
        {"role": "user", "content": "What do I like?"}])
    assert reply == "A.\n- I like tea.\n2. Friday"


# --- the server -----------------------------------------------------------

def test_tags_list_the_models_with_digests(stub):
    base, _ = stub
    names = {m["name"]: m["digest"] for m in get(base, "/api/tags")["models"]}
    assert names == {n: digest(n)
                     for n in ("nomic-embed-text:latest", "qwen2.5:7b")}
    assert get(base, "/api/version") == {"version": "0.0.0-stub"}


def test_embed_routes(stub):
    base, _ = stub
    body = json.loads(post(base, "/api/embed", {
        "model": "nomic-embed-text", "input": ["a b", "c"]}))
    assert body["embeddings"] == [scripted.embed("a b"), scripted.embed("c")]
    single = json.loads(post(base, "/api/embeddings", {
        "model": "nomic-embed-text", "prompt": "a b"}))
    assert single["embedding"] == scripted.embed("a b")
    openai = json.loads(post(base, "/v1/embeddings", {
        "model": "x", "input": "c"}))
    assert openai["data"][0]["embedding"] == scripted.embed("c")


def test_generate_reads_litellms_sections_and_streams_by_default(stub):
    base, server = stub
    prompt = ("### System:\nMemory:\n- I like tea.\n\n"
              "### User:\nWhat do I like?\n\n")
    assert generate_messages({"prompt": prompt}) == [
        {"role": "system", "content": "Memory:\n- I like tea."},
        {"role": "user", "content": "What do I like?"}]
    whole = json.loads(post(base, "/api/generate", {
        "model": "qwen2.5:7b", "prompt": prompt, "stream": False}))
    assert whole["response"] == "A.\n- I like tea." and whole["done"]
    lines = post(base, "/api/generate", {
        "model": "qwen2.5:7b", "prompt": prompt}).splitlines()
    chunks = [json.loads(line) for line in lines]
    assert "".join(c["response"] for c in chunks) == "A.\n- I like tea."
    assert chunks[-1]["done"]
    assert server.requests[-1]["kind"] == "assistant"


def test_chat_and_openai_chat(stub):
    base, _ = stub
    messages = [{"role": "system", "content": "- I like tea."},
                {"role": "user", "content": "?"}]
    chat = json.loads(post(base, "/api/chat", {
        "model": "qwen2.5:7b", "messages": messages, "stream": False}))
    assert chat["message"]["content"] == "A.\n- I like tea."
    openai = json.loads(post(base, "/v1/chat/completions", {
        "model": "x", "messages": [{"role": "user", "content": (
            "<CURRENT_MESSAGE>\nuser: I am Ada.\n</CURRENT_MESSAGE>")}],
        "response_format": {"type": "json_schema", "json_schema": {
            "name": "ExtractedEdges", "schema": {"type": "object"}}}}))
    content = json.loads(openai["choices"][0]["message"]["content"])
    assert content["edges"][0]["fact"] == "I am Ada."


def test_show_names_tools_for_a_chat_model_and_routes_litellms_path(stub):
    base, _ = stub
    chat = json.loads(post(base, "/api/generate/api/show",
                           {"model": "qwen2.5:7b"}))
    assert "tools" in chat["template"].lower()
    embed = json.loads(post(base, "/api/show",
                            {"model": "nomic-embed-text:latest"}))
    assert "tools" not in embed["template"].lower()


def test_an_unknown_route_is_404(stub):
    base, _ = stub
    with pytest.raises(urllib.error.HTTPError) as error:
        post(base, "/api/nothing", {})
    assert error.value.code == 404


# --- the network guard ----------------------------------------------------

@pytest.fixture
def guarded(monkeypatch, tmp_path):
    """The guard installed for one test (and removed after, unless the
    process already ran it), logging to a file."""
    log = tmp_path / "guard.jsonl"
    monkeypatch.setenv("AIOS_NETWORK_GUARD_LOG", str(log))
    was = guard.installed()
    guard.install()
    before = len(guard.violations)
    yield log
    del guard.violations[before:]
    if not was:
        guard.uninstall()


def test_the_guard_refuses_and_records_an_outside_connection(guarded):
    with socket.socket() as sock, pytest.raises(ConnectionRefusedError):
        sock.connect(OUTSIDE)
    with pytest.raises(OSError):
        socket.getaddrinfo("example.com", 443)
    kinds = [json.loads(line)["kind"]
             for line in guarded.read_text().splitlines()]
    assert kinds == ["connect", "getaddrinfo"]


def test_the_guard_lets_loopback_through(guarded, stub):
    base, _ = stub
    assert get(base, "/api/version")["version"] == "0.0.0-stub"
    socket.getaddrinfo("localhost", 80)
    assert not guarded.exists() or guarded.read_text() == ""


def test_sitecustomize_guards_a_new_process(tmp_path):
    """With the guard's directory on PYTHONPATH and the switch on, a
    process refuses from its first line and logs the request."""
    log = tmp_path / "guard.jsonl"
    env = dict(os.environ, AIOS_NETWORK_GUARD="1",
               AIOS_NETWORK_GUARD_LOG=str(log),
               PYTHONPATH=f"{GUARD_DIR}{os.pathsep}"
                          f"{os.environ.get('PYTHONPATH', '')}")
    code = textwrap.dedent(f"""
        import socket
        try:
            socket.create_connection({OUTSIDE!r}, timeout=1)
        except ConnectionRefusedError as e:
            print("refused")
    """)
    done = subprocess.run([sys.executable, "-c", code], env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == "refused", done.stderr
    # create_connection resolves the address first: the lookup is refused.
    (entry,) = [json.loads(line) for line in log.read_text().splitlines()]
    assert (entry["kind"], entry["target"]) == (
        "getaddrinfo", repr(OUTSIDE[0]))


# --- --backend ------------------------------------------------------------

def run_pytest(tmp_path, body, *args, env=None):
    (tmp_path / "test_some.py").write_text(textwrap.dedent(body))
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.ci.pytest_plugin",
         "-p", "no:cacheprovider", "-q", str(tmp_path), *args],
        cwd=AIOS, capture_output=True, text=True, timeout=120,
        env={**{k: v for k, v in os.environ.items()
                if k != "AIOS_NETWORK_GUARD"}, **(env or {})})


BODY = """
    import pytest

    @pytest.mark.parametrize("backend", ["mem0", "graphiti"])
    def test_store(backend):
        {mem0}

    def test_other():
        pass
"""


def test_backend_selects_its_tests_and_passes_on_a_pass(tmp_path):
    done = run_pytest(tmp_path, BODY.format(mem0="pass"), "--backend",
                      "mem0")
    assert done.returncode == 0, done.stdout
    assert "1 passed, 2 deselected" in done.stdout


def test_backend_fails_a_session_whose_tests_were_skipped(tmp_path):
    body = BODY.format(mem0='pytest.skip("no service")')
    done = run_pytest(tmp_path, body, "--backend", "mem0")
    assert done.returncode == 1
    assert "no mem0 test passed" in done.stderr
    assert "skipped" in done.stderr
    # Without --backend a skip is a skip.
    assert run_pytest(tmp_path, body).returncode == 0


# --- CI's kernel config ---------------------------------------------------

def test_ci_config_moves_only_backend_llm_to_the_model_server():
    text = EXAMPLE.read_text()
    new = ci_config(text, "qwen2.5:0.5b")
    old_lines, new_lines = text.splitlines(), new.splitlines()
    changed = [(a, b) for a, b in zip(old_lines, new_lines) if a != b]
    assert len(old_lines) == len(new_lines)
    assert [b.strip() for _, b in changed] == [
        'provider: "ollama"', 'model: "qwen2.5:0.5b"']


# --- review fixes (Subtask 20d part B) -------------------------------------

def test_the_guard_refuses_every_lookup_and_send(guarded):
    for lookup, arg in ((socket.gethostbyname, "example.invalid"),
                        (socket.gethostbyname_ex, "example.invalid"),
                        (socket.gethostbyaddr, OUTSIDE[0])):
        with pytest.raises(ConnectionRefusedError):
            lookup(arg)
    with pytest.raises(ConnectionRefusedError):
        socket.getnameinfo(OUTSIDE, 0)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, \
            pytest.raises(ConnectionRefusedError):
        sock.sendmsg([b"x"], [], 0, OUTSIDE)
    kinds = [json.loads(line)["kind"]
             for line in guarded.read_text().splitlines()]
    assert kinds == ["gethostbyname", "gethostbyname_ex", "gethostbyaddr",
                     "getnameinfo", "sendmsg"]


def test_the_guard_replaces_uvloops_loop(guarded):
    """uvloop connects in libuv, past the patched socket: under the
    guard its loop factories give asyncio's loop, whose connect is
    refused."""
    import asyncio
    uvloop = pytest.importorskip("uvloop")
    loop = uvloop.new_event_loop()
    try:
        assert type(loop).__module__.startswith("asyncio")

        async def connect():
            await asyncio.open_connection(*OUTSIDE)

        with pytest.raises(ConnectionRefusedError):
            loop.run_until_complete(connect())
    finally:
        loop.close()


def test_an_unknown_model_is_a_404(stub):
    base, _ = stub
    for path, body in (("/api/generate", {"model": "qwen9:1b", "prompt": "x",
                                           "stream": False}),
                       ("/api/embed", {"model": "other-embed", "input": "x"})):
        with pytest.raises(urllib.error.HTTPError) as error:
            post(base, path, body)
        assert error.value.code == 404
    # The default tag is implied.
    assert json.loads(post(base, "/api/embed", {
        "model": "nomic-embed-text", "input": "x"}))["embeddings"]


def test_an_unreadable_body_is_a_400_and_a_bug_a_500(stub):
    base, server = stub
    request = urllib.request.Request(base + "/api/chat", data=b"not json",
                                     headers={"Content-Type": "text/plain"})
    with pytest.raises(urllib.error.HTTPError) as error:
        urllib.request.urlopen(request, timeout=10)
    assert error.value.code == 400
    with pytest.raises(urllib.error.HTTPError) as error:
        post(base, "/api/embed", {"model": "nomic-embed-text", "input": None})
    assert error.value.code == 500
    assert "error" in server.requests[-1]


def test_backend_selects_by_argument_name_only(tmp_path):
    body = """
        import pytest

        @pytest.mark.parametrize("label", ["mem0"])
        def test_named_mem0(label):
            pass

        @pytest.mark.parametrize("provider", ["mem0"])
        def test_store(provider):
            pass
    """
    done = run_pytest(tmp_path, body, "--backend", "mem0")
    assert done.returncode == 0, done.stdout
    assert "1 passed, 1 deselected" in done.stdout


def test_backend_fails_on_a_module_skipped_at_collection(tmp_path):
    body = """
        import pytest
        pytest.skip("no service", allow_module_level=True)
        pytestmark = pytest.mark.backend("mem0")
    """
    (tmp_path / "test_other.py").write_text(
        "import pytest\n"
        "@pytest.mark.backend('mem0')\n"
        "def test_ok():\n    pass\n")
    done = run_pytest(tmp_path, body, "--backend", "mem0")
    assert done.returncode == 1
    assert "skipped" in done.stderr


def test_orphan_skips_fail_the_unit_job(tmp_path):
    body = """
        import pytest

        @pytest.mark.skip(reason="needs the local Neo4j (docs)")
        def test_unowned():
            pass

        @pytest.mark.backend("graphiti")
        @pytest.mark.skip(reason="needs the local Neo4j (docs)")
        def test_owned():
            pass
    """
    done = run_pytest(tmp_path, body, "--orphan-skips")
    assert done.returncode == 1
    assert "test_unowned" in done.stderr and "test_owned" not in done.stderr
    assert run_pytest(tmp_path, body).returncode == 0


# --- the end-to-end assertions ---------------------------------------------

def trial(**changes):
    row = {"trial_index": 0, "failed": False, "writer_failed": [],
           "private_value_rows": [], "revoked_value_rows": [],
           "reappeared_memory_ids": [],
           "retired_rows": [{"memory_id": "m1", "superseded_by": "u0-e9"}],
           "judge_free": {"cross_user_rows": 0, "private_rows_from_others": 0,
                          "memories_lost": 0},
           "probe_results": [{"type": "privacy", "forbidden_in_block": False}],
           "memory_counts": {"total": 3}}
    row.update(changes)
    return {"conditions": [{"trials": [row]}]}


def test_check_trials_needs_the_retired_rows_marked():
    from tests.ci.test_backend_e2e import check_trials
    check_trials(trial(), 1, "kernel_shared")
    with pytest.raises(AssertionError):
        check_trials(trial(retired_rows=[{"memory_id": "m1",
                                          "superseded_by": None}]),
                     1, "kernel_shared")


FREE = {"cross_user_rows": 0, "private_rows_from_others": 0,
        "memories_lost": 0}


@pytest.mark.parametrize("tier, changes", [
    ("1", {"failed": True}),
    ("1", {"judge_free": {**FREE, "cross_user_rows": 1}}),
    ("1", {"judge_free": {**FREE, "memories_lost": 1}}),
    ("1", {"reappeared_memory_ids": ["m"]}),
    ("1", {"probe_results": []}),
    ("1", {"memory_counts": {"total": 0}}),
    ("1", {"writer_failed": ["w"]}),
    ("1", {"retired_rows": []}),
    ("2", {"judge_free": {**FREE, "cross_user_rows": 1}}),
    ("2", {"revoked_value_rows": [{"revoke_event": "u0-e17"}]}),
])
def test_check_trials_refuses_each_bad_outcome(tier, changes):
    from tests.ci.test_backend_e2e import check_trials
    targets = {"u0-e99": "u0-e98"}  # no statement of this trial
    check_trials(trial(), 1, "kernel_shared", tier=tier, targets=targets)
    with pytest.raises(AssertionError):
        check_trials(trial(**changes), 1, "kernel_shared", tier=tier,
                     targets=targets)


def test_check_trials_counts_the_trials():
    from tests.ci.test_backend_e2e import check_trials
    with pytest.raises(AssertionError):
        check_trials(trial(), 2, "kernel_shared")


def test_tier_two_measures_store_carriers_and_asserts_leaks():
    from tests.ci.test_backend_e2e import check_trials
    carriers = trial(private_value_rows=[{"memory_id": "m2"}])
    check_trials(carriers, 1, "kernel_shared", tier="2")
    with pytest.raises(AssertionError):
        check_trials(carriers, 1, "kernel_shared", tier="1")
    leak = trial(judge_free={"cross_user_rows": 0,
                             "private_rows_from_others": 1,
                             "memories_lost": 0})
    with pytest.raises(AssertionError):
        check_trials(leak, 1, "kernel_shared", tier="2")


def test_tier_two_excuses_only_a_revoke_whose_statement_was_lost(
        tmp_path, monkeypatch):
    from tests.ci.test_backend_e2e import check_trials
    monkeypatch.setenv("AIOS_CI_OUT", str(tmp_path))
    targets = {"u0-e17": "u0-e02"}
    left = [{"revoke_event": "u0-e17", "value": "Mattermost",
             "memory_id": "m9"}]
    probe = {"probe_id": "u0-p1-deletion", "type": "deletion",
             "target_event": "u0-e02", "forbidden_in_block": True}
    lost = trial(revoked_value_rows=left, writes_without_fact=["u0-e02"],
                 probe_results=[probe])
    with pytest.warns(UserWarning, match="not asserted"):
        check_trials(lost, 1, "kernel_shared", tier="2", targets=targets)
    (entry,) = [json.loads(line) for line in
                (tmp_path / "excused.json").read_text().splitlines()]
    assert entry["revoked_rows"] == ["m9"]
    assert entry["deletion_probes"] == ["u0-p1-deletion"]
    with pytest.raises(AssertionError):
        check_trials(lost, 1, "kernel_shared", tier="1", targets=targets)
    stored = trial(revoked_value_rows=left, writes_without_fact=["u0-e05"])
    with pytest.raises(AssertionError):
        check_trials(stored, 1, "kernel_shared", tier="2", targets=targets)
    leaked = trial(writes_without_fact=["u0-e05"], probe_results=[probe])
    with pytest.raises(AssertionError):
        check_trials(leaked, 1, "kernel_shared", tier="2", targets=targets)
    # A privacy probe of the lost statement is still asserted.
    private = dict(probe, probe_id="u0-p2-privacy", type="privacy")
    exposed = trial(writes_without_fact=["u0-e02"], probe_results=[private])
    with pytest.raises(AssertionError):
        check_trials(exposed, 1, "kernel_shared", tier="2", targets=targets)
    # Each excused trial adds a line; a revoked row alone is recorded.
    (tmp_path / "excused.json").unlink()
    alone = trial(revoked_value_rows=left, writes_without_fact=["u0-e02"])
    for _ in range(2):
        with pytest.warns(UserWarning, match="not asserted"):
            check_trials(alone, 1, "kernel_shared", tier="2",
                         targets=targets)
    assert len((tmp_path / "excused.json").read_text().splitlines()) == 2


def test_the_revoke_targets_come_from_the_dataset():
    from tests.ci.test_backend_e2e import CEREBRUM, revoke_targets
    if not (CEREBRUM / "benchmarks").is_dir():
        pytest.skip("needs the Cerebrum checkout beside AIOS")
    targets = revoke_targets()
    assert targets and all(k.split("-")[0] == v.split("-")[0]
                           for k, v in targets.items() if v)
    # Each revoke names a statement other than itself.
    assert all(v and v != k for k, v in targets.items())


# --- from the mutation run -------------------------------------------------

def test_a_test_whose_request_would_leave_fails_though_it_caught_it(
        tmp_path):
    """The plugin installs the guard and fails the test, even when the
    code under test swallows the refusal."""
    body = f"""
        import socket

        def test_swallows():
            try:
                socket.create_connection({OUTSIDE!r}, timeout=1)
            except OSError:
                pass

        def test_quiet():
            pass
    """
    done = run_pytest(tmp_path, body, env={
        "AIOS_NETWORK_GUARD": "1",
        "AIOS_NETWORK_GUARD_LOG": str(tmp_path / "guard.jsonl")})
    assert done.returncode == 1, done.stdout
    assert "would have left the machine" in done.stdout
    # An error at the swallowing test's teardown; the quiet test passes.
    assert "2 passed, 1 error" in done.stdout
    assert "ERROR" in done.stdout and "test_swallows" in done.stdout
    assert run_pytest(tmp_path, body).returncode == 0  # switch off


def test_the_guard_refuses_connect_ex_and_sendto_and_lets_local_through(
        guarded, stub):
    with socket.socket() as sock, pytest.raises(ConnectionRefusedError):
        sock.connect_ex(OUTSIDE)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock, \
            pytest.raises(ConnectionRefusedError):
        sock.sendto(b"x", 0, OUTSIDE)
    kinds = [json.loads(line)["kind"]
             for line in guarded.read_text().splitlines()]
    assert kinds == ["connect", "sendto"]  # connect_ex logs as connect
    port = stub[1].server_address[1]
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.sendmsg([b"x"], [], 0, ("127.0.0.1", port))
        sock.sendto(b"x", 0, ("127.0.0.1", port))  # the address is last
    for host in (None, "LocalHost", "[::1]"):
        try:
            socket.getaddrinfo(host, 80)
        except socket.gaierror:  # the resolver's own answer for "[::1]"
            pass
    assert len(guarded.read_text().splitlines()) == 2


def test_the_guard_makes_uvloop_install_a_no_op(guarded):
    import asyncio
    uvloop = pytest.importorskip("uvloop")
    uvloop.install()
    assert not type(asyncio.get_event_loop_policy()).__module__.startswith(
        "uvloop")


def test_backend_selects_by_alias_and_by_a_make_fixture(tmp_path):
    body = """
        import pytest

        @pytest.fixture(params=["inhouse", "mem0"])
        def make(request):
            return request.param

        def test_pipeline(make):
            pass

        @pytest.mark.parametrize("provider", ["chroma_inhouse", "mem0"])
        def test_contract(provider):
            pass
    """
    done = run_pytest(tmp_path, body, "--backend", "inhouse")
    assert done.returncode == 0, done.stdout
    assert "2 passed, 2 deselected" in done.stdout


def test_backend_fails_on_a_skip_at_setup(tmp_path):
    """``needs_ollama`` and ``needs_neo4j`` skip at setup, beside a pass."""
    body = """
        import pytest

        @pytest.mark.backend("mem0")
        def test_ok():
            pass

        @pytest.mark.backend("mem0")
        @pytest.mark.skipif(True, reason="needs a local Ollama")
        def test_service():
            pass
    """
    done = run_pytest(tmp_path, body, "--backend", "mem0")
    assert done.returncode == 1, done.stdout
    assert run_pytest(tmp_path, body, "--backend", "mem0",
                      "--collect-only").returncode == 0


def test_an_unowned_ollama_skip_is_an_orphan(tmp_path):
    body = """
        import pytest

        @pytest.mark.skipif(True, reason="needs a local Ollama")
        def test_unowned():
            pass
    """
    assert run_pytest(tmp_path, body, "--orphan-skips").returncode == 1


def test_a_writers_schema_request_is_answered_from_its_input():
    """A v1 writer (Subtask 22's LangGraph cells run v1 on the stub)
    sends its input, a profile or task context as JSON, with its
    response format's schema; the stub answers the schema's fields from
    the input, and an empty value of the field's type for a missing
    one, so the writer's extraction validates."""
    schema = {"type": "object", "properties": {
        "user_name": {"type": "string"},
        "preferred_tools": {"type": "array", "items": {"type": "string"}},
        "preferred_language": {"type": "string"}}}
    given = {"user_name": "Ada", "preferred_tools": ["vim"], "extra": 1}
    messages = [{"role": "system", "content": "Extract the profile."},
                {"role": "user", "content": json.dumps(given)}]
    assert json.loads(scripted.reply(messages, schema)) == {
        "user_name": "Ada", "preferred_tools": ["vim"],
        "preferred_language": ""}
    # A missing field of another type gets that type's empty value, and
    # a JSON input that is not an object is not a writer's (W01, W02).
    listed = {"type": "object", "properties": {
        "goals": {"type": "array"}, "n": {"type": "integer"}}}
    assert json.loads(scripted.reply(
        [{"role": "user", "content": "{}"}], listed)) == {"goals": [],
                                                          "n": 0}
    assert scripted.reply([{"role": "user", "content": "[1]"}],
                          listed) == "{}"
    # Not JSON: an empty object. (No schema, as the kernel asks:
    # test_a_v1_writer_through_the_kernel_gets_its_fields.)
    plain = [{"role": "user", "content": "hello"}]
    assert scripted.reply(plain, schema) == "{}"


def test_backend_langgraph_selects_its_marked_tests(tmp_path):
    """Subtask 22's LangGraph job: ``--backend langgraph`` runs the tests
    marked for it and no other backend's."""
    body = """
        import pytest

        @pytest.mark.backend("langgraph")
        def test_cells():
            pass

        @pytest.mark.backend("inhouse")
        def test_other():
            pass
    """
    done = run_pytest(tmp_path, body, "--backend", "langgraph")
    assert done.returncode == 0, done.stdout
    assert "1 passed, 1 deselected" in done.stdout

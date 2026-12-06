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

def run_pytest(tmp_path, body, *args):
    (tmp_path / "test_some.py").write_text(textwrap.dedent(body))
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-p", "tests.ci.pytest_plugin",
         "-p", "no:cacheprovider", "-q", str(tmp_path), *args],
        cwd=AIOS, capture_output=True, text=True, timeout=120,
        env={k: v for k, v in os.environ.items()
             if k != "AIOS_NETWORK_GUARD"})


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

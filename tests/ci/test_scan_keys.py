"""scripts/ci/scan_keys.py: CI's scan of a change's added lines for
key-shaped strings (docs/CI.md). Every key-shaped string here is built
at run time, so this file holds none for the scan to find."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.ci.scan_keys import hits, main

AIOS = Path(__file__).resolve().parents[2]
HEX = "9f8e7d6c5b4a" * 3  # 36 characters, no marker of a fake
WORDS = "Zq8vX2mN4pL7rT9wK3"  # 18 characters, no word of a fake


@pytest.mark.parametrize("line, kind", [
    ("OPENAI_API_KEY=" + "sk-" + "Qw" * 12, "openai"),
    ("token = '" + "ghp_" + "Ab3" * 12 + "'", "github"),
    ("aws " + "AKIA" + "Q7RZ" * 4, "aws"),
    ("hub " + "hf_" + "Ab3" * 11, "huggingface"),
    ("-----BEGIN " + "RSA PRIVATE KEY-----", "private_key"),
    ("AZURE_API_KEY=" + HEX, "assignment"),
    ('"api_key": "' + HEX + '"', "assignment"),
    ("api-key: " + HEX, "assignment"),
    ("NEO4J_PASSWORD=" + WORDS, "assignment"),
    ('DB_PASSWORD: "' + WORDS + '"', "assignment"),
    ("HF_TOKEN=" + WORDS, "assignment"),
    ("AZURE_OPENAI_KEY=" + HEX, "assignment"),
    ("TEST_API_KEY=" + HEX, "assignment"),
    ("LOCAL_API_KEY=" + HEX, "assignment"),
    ('  openai: "' + HEX + '"', "provider_key"),
    ('  azure: "' + HEX + '"', "provider_key"),
    ("CLIENT_SECRET=" + WORDS, "assignment"),
    ("API_KEY=" + WORDS[:16], "assignment"),  # the shortest value found
    ("google " + "AIza" + "Ab3" * 11 + "Zq", "google"),
    ("slack " + "xoxb-" + "Ab3" * 4, "slack"),
    ("groq " + "gsk_" + "Ab3" * 14, "groq"),
    # A harmless assignment before a key does not hide the key.
    ("API_KEY=Zq8vX2mN4p-test-L7rT9 AZURE_API_KEY=" + HEX, "assignment"),
])
def test_a_key_shaped_string_is_found(line, kind):
    found = hits(line)
    assert [name for name, _ in found][:1] == [kind]


@pytest.mark.parametrize("line", [
    "api_key = config_manager.get_api_key('openai')",
    'NEO4J_PASSWORD="ci-neo4j-password"',
    "AZURE_API_KEY=azure-test-key-0123456789abcdef",
    "api_key: ${{ inputs.key }}",
    "commit 9f8e7d6c5b4a9f8e7d6c5b4a9f8e7d6c5b4a",
    '  openai: ""    # OpenAI API key',
    '"ms_per_completion_token": 18.234567890123,',
    'NEO4J_PASSWORD="neo4j-password-123"',
    "    session_token = current_session_token()",
    "API_KEY=" + WORDS[:15],  # under 16 characters
    # Each marker alone passes a value.
    "API_KEY=Zq8vX2mN4p-test-L7rT9",
    "API_KEY=Zq8vX2mN4p-ci-L7rT9wK",
    "API_KEY=Zq8v0123456789X2mN",
    "ms_token: 1234567890123456",  # a number
    "API_KEY=keys/example/abcdefgh",  # words split at "/" too
])
def test_code_placeholders_and_hashes_pass(line):
    assert hits(line) == []


def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)
    git("init", "-q")
    git("config", "user.email", "ci@example.invalid")
    git("config", "user.name", "ci")
    return git


def test_main_scans_every_commit_and_prints_no_value(tmp_path, capsys):
    git = repo(tmp_path)
    (tmp_path / "a.txt").write_text("hello\n")
    git("add", "."), git("commit", "-qm", "one")
    (tmp_path / "a.txt").write_text(
        "hello\nworld\nAZURE_API_KEY=" + HEX + "\n")
    git("commit", "-qam", "two: a key")
    two = subprocess.run(["git", "-C", str(tmp_path), "rev-parse",
                          "HEAD"], capture_output=True, text=True
                         ).stdout.strip()
    (tmp_path / "a.txt").write_text("hello\n")
    git("commit", "-qam", "three: the key removed")
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        # The tree of HEAD~2 and HEAD is the same: the key is found in
        # the commit that added it.
        assert main(["HEAD~2", "HEAD"]) == 1
        out = capsys.readouterr().out
        # The commit that added it, and the key's own line.
        assert f"{two[:12]}:a.txt:3: assignment, 36 characters" in out
        assert HEX[:4] not in out
        # A new branch (BASE all zeros, no origin/main): from HEAD's
        # parent, which no longer adds it.
        assert main(["0" * 40, "HEAD"]) == 0
        assert main(["HEAD", "HEAD"]) == 0
    finally:
        os.chdir(cwd)


def test_the_cli_runs_from_the_checkout():
    done = subprocess.run(
        [sys.executable, "scripts/ci/scan_keys.py", "--files",
         "scripts/ci/scan_keys.py"], cwd=AIOS, capture_output=True,
        text=True)
    assert done.returncode == 0, done.stdout


def test_files_are_scanned_with_their_line_numbers(tmp_path, capsys):
    path = tmp_path / "x.env"
    path.write_text("x\nAZURE_API_KEY=" + HEX + "\n")
    assert main(["--files", str(path)]) == 1
    assert f"{path}:2: assignment" in capsys.readouterr().out

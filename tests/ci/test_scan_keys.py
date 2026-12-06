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


@pytest.mark.parametrize("line, kind", [
    ("OPENAI_API_KEY=" + "sk-" + "Qw" * 12, "openai"),
    ("token = '" + "ghp_" + "Ab3" * 12 + "'", "github"),
    ("aws " + "AKIA" + "Q7RZ" * 4, "aws"),
    ("-----BEGIN " + "RSA PRIVATE KEY-----", "private_key"),
    ("AZURE_API_KEY=" + HEX, "assignment"),
    ('"api_key": "' + HEX + '"', "assignment"),
    ("api-key: " + HEX, "assignment"),
])
def test_a_key_shaped_string_is_found_and_masked(line, kind):
    found = hits(line)
    assert [name for name, _ in found][:1] == [kind]
    for _, value in found:
        assert value[4:].strip("*") == ""  # four characters, then stars


@pytest.mark.parametrize("line", [
    "api_key = config_manager.get_api_key('openai')",
    'NEO4J_PASSWORD="ci-neo4j-password"',
    "AZURE_API_KEY=azure-test-key-0123456789abcdef",
    "api_key: ${{ inputs.key }}",
    "commit 9f8e7d6c5b4a9f8e7d6c5b4a9f8e7d6c5b4a",
])
def test_code_placeholders_and_hashes_pass(line):
    assert hits(line) == []


def test_main_scans_the_added_lines_of_a_range(tmp_path, capsys):
    def git(*args):
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True,
                       capture_output=True)
    git("init", "-q")
    git("config", "user.email", "ci@example.invalid")
    git("config", "user.name", "ci")
    (tmp_path / "a.txt").write_text("hello\n")
    git("add", "."), git("commit", "-qm", "one")
    (tmp_path / "a.txt").write_text("hello\nAZURE_API_KEY=" + HEX + "\n")
    git("commit", "-qam", "two")
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        assert main(["HEAD~1", "HEAD"]) == 1
        out = capsys.readouterr().out
        assert "a.txt:2: assignment 9f8e" in out
        assert HEX not in out
        # A new branch (BASE all zeros, no origin/main): HEAD's commit.
        assert main(["0" * 40, "HEAD"]) == 1
        assert main(["HEAD", "HEAD"]) == 0
    finally:
        os.chdir(cwd)


def test_the_cli_runs_from_the_checkout():
    done = subprocess.run(
        [sys.executable, "scripts/ci/scan_keys.py", "--files",
         "scripts/ci/scan_keys.py"], cwd=AIOS, capture_output=True,
        text=True)
    assert done.returncode == 0, done.stdout

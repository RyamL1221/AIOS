"""Scan the lines a change adds for key-shaped strings (docs/CI.md).

CI holds no key, so it cannot look for the configured values as
scripts/archive_artifacts.py does on the development machine; it looks
for their shapes instead: provider key prefixes (OpenAI, Anthropic,
GitHub, AWS, Google, Slack), private-key headers, and a long value
assigned to a secret-named setting (``..._API_KEY``, ``...SECRET``,
``...PASSWORD``, ``...TOKEN``). A value that says it is not a key
(test, example, fake, stub, placeholder, ...) passes. Hits are printed
masked: the first four characters, never the value.

    python scripts/ci/scan_keys.py BASE HEAD    # lines added in BASE..HEAD
    python scripts/ci/scan_keys.py --files PATH...

BASE may be empty or all zeros (a new branch): the commits HEAD has and
origin/main has not are scanned, or HEAD's own commit without it.
Exit status: 0 clean, 1 a key-shaped string, 2 a usage error.
"""
import argparse
import re
import subprocess
import sys
from typing import Iterable, List, Tuple

PATTERNS = [
    ("openai", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("github", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("aws", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("private_key", re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("assignment", re.compile(
        r"(?i)\b[A-Z0-9_]*(?:API[_-]?KEY|SECRET(?:_KEY)?|PASSWORD|"
        r"ACCESS_?TOKEN|AUTH_?TOKEN)\b[\"']?\s*[:=]\s*[\"']?"
        r"([A-Za-z0-9/+=_.-]{16,})")),
]
# A value that names itself as not a key.
HARMLESS = re.compile(
    r"(?i)test|example|dummy|fake|stub|placeholder|redacted|changeme|"
    r"synthetic|password|your[_-]|xxxx|sample|local|ci[_-]|not[_-]a[_-]|"
    r"0123456789|\$\{|\{\{|<")
# Code, not a value: ``config.get_api_key``.
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$")
ZERO = re.compile(r"^0*$")


def masked(value: str) -> str:
    return value[:4] + "*" * min(len(value) - 4, 12)


def hits(text: str) -> List[Tuple[str, str]]:
    """``(pattern, masked value)`` for each key-shaped string."""
    found = []
    for name, pattern in PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(match.lastindex or 0)
            if HARMLESS.search(value) or HARMLESS.search(match.group(0)):
                continue
            if IDENTIFIER.match(value):
                continue
            found.append((name, masked(value)))
    return found


def git(*args: str) -> str:
    return subprocess.run(["git", *args], capture_output=True, text=True,
                          check=True).stdout


def valid(rev: str) -> bool:
    if not rev or ZERO.match(rev):
        return False
    return subprocess.run(["git", "rev-parse", "--verify", "-q",
                           f"{rev}^{{commit}}"], capture_output=True
                          ).returncode == 0


def added_lines(base: str, head: str) -> Iterable[Tuple[str, int, str]]:
    """``(file, line, text)`` of each line ``base..head`` adds."""
    if not valid(base):
        base = ""
        if valid("origin/main"):
            base = git("merge-base", head, "origin/main").strip()
        if not base and valid(f"{head}~1"):
            base = f"{head}~1"
    args = ["diff", "--unified=0", "--no-color", "--no-ext-diff"]
    diff = git(*args, base, head) if base else git(
        "show", "--format=", "--unified=0", "--no-color", head)
    path, number = "", 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            number = int(match.group(1)) if match else 0
        elif line.startswith("+") and not line.startswith("+++"):
            yield path, number, line[1:]
            number += 1


def file_lines(paths) -> Iterable[Tuple[str, int, str]]:
    for path in paths:
        with open(path, errors="replace") as handle:
            for number, line in enumerate(handle, 1):
                yield path, number, line


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("range", nargs="*", help="BASE HEAD")
    parser.add_argument("--files", nargs="+")
    args = parser.parse_args(argv)
    if args.files:
        lines = file_lines(args.files)
    elif len(args.range) == 2:
        lines = added_lines(*args.range)
    else:
        parser.print_usage(sys.stderr)
        return 2
    found = 0
    scanned = 0
    for path, number, text in lines:
        scanned += 1
        for name, value in hits(text):
            found += 1
            print(f"scan_keys: {path}:{number}: {name} {value}")
    print(f"scan_keys: {scanned} line(s) scanned, {found} key-shaped "
          "string(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

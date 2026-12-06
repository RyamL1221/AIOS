"""Scan the lines a change adds for key-shaped strings (docs/CI.md).

CI holds no key, so it cannot look for the configured values as
scripts/archive_artifacts.py does on the development machine; it looks
for their shapes instead:

- provider key prefixes (OpenAI ``sk-``, Anthropic ``sk-ant-``, GitHub,
  AWS, Google, Slack, Hugging Face ``hf_``, Groq ``gsk_``) and
  private-key headers;
- a value of 16 or more characters assigned to a secret-named setting
  (a name ending in ``API_KEY``/``API-KEY``, ``OPENAI_KEY``,
  ``SECRET``, ``SECRET_KEY``, ``PASSWORD`` or ``TOKEN``), in code, env
  files, JSON or YAML;
- a value of 20 or more characters under a provider's name in a YAML
  key list (``openai: "..."``, as config.yaml's ``api_keys``).

A value is passed only when the value itself says it is not a key: one
of its words (split at ``-_./:``) is test, example, dummy, fake, stub,
placeholder, redacted, changeme, synthetic, sample, password or the
like; it holds ``0123456789``; it is a number, a template (``${{``,
``${``, ``<...>``) or a code name (``config.get_api_key``,
``current_session_token``). The setting's name never passes a value.
A hit is printed as its file, line, pattern and length, never any part
of the value.

    python scripts/ci/scan_keys.py BASE HEAD    # every commit's added lines
    python scripts/ci/scan_keys.py --files PATH...

With BASE and HEAD every commit from their merge base to HEAD is
scanned, merges left out, so a key added by one commit and removed by
a later one is still found. BASE may be empty or all zeros (a new
branch): the start is then HEAD's merge base with origin/main, or
HEAD's parent. Binary files are not scanned.
Exit status: 0 clean, 1 a key-shaped string, 2 a usage error.
"""
import argparse
import re
import subprocess
import sys
from typing import Iterable, List, Tuple

SECRET_NAME = (r"(?:API[_-]?KEY|OPENAI_KEY|SECRET(?:_KEY)?|PASSWORD|"
               r"TOKEN)")
PATTERNS = [
    ("openai", re.compile(r"\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}")),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("github", re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("aws", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("google", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("huggingface", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("groq", re.compile(r"\bgsk_[A-Za-z0-9]{40,}")),
    ("private_key", re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----")),
    ("assignment", re.compile(
        r"(?i)\b[A-Z0-9_-]*" + SECRET_NAME + r"\b[\"']?\s*[:=]\s*[\"']?"
        r"([A-Za-z0-9/+=_.-]{16,})")),
    ("provider_key", re.compile(
        r"(?i)^\s*(?:openai|azure|anthropic|gemini|groq|deepseek|novita|"
        r"mistral|cohere|auth_token)\s*:\s*[\"']?([A-Za-z0-9/+=_.-]{20,})")),
]
HARMLESS_WORDS = {
    "test", "tests", "example", "examples", "dummy", "fake", "stub",
    "placeholder", "redacted", "changeme", "synthetic", "sample", "xxxx",
    "your", "not", "none", "null", "ci", "password",
}
NUMBER = re.compile(r"^[0-9.eE+-]+$")
TEMPLATE = re.compile(r"\$\{|\{\{|<")
# Code, not a value: ``config.get_api_key``.
IDENTIFIER = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+$"  # a.b_c
    r"|^[a-z]+(?:_[a-z]+)+$")  # current_session_token
ZERO = re.compile(r"^0*$")


def harmless(value: str) -> bool:
    """Whether the value itself says it is not a key."""
    if "0123456789" in value or TEMPLATE.search(value):
        return True
    if IDENTIFIER.match(value) or NUMBER.match(value):
        return True
    words = {w.lower() for w in re.split(r"[-_./:]", value) if w}
    return bool(words & HARMLESS_WORDS)


def hits(text: str) -> List[Tuple[str, int]]:
    """``(pattern, length of the value)`` for each key-shaped string."""
    found = []
    for name, pattern in PATTERNS:
        for match in pattern.finditer(text):
            value = match.group(match.lastindex or 0)
            if harmless(value):
                continue
            found.append((name, len(value)))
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


def start_of(base: str, head: str) -> str:
    """Where the scan starts: the merge base of BASE and HEAD, else of
    HEAD and origin/main, else HEAD's parent; "" for a root commit."""
    for other in (base, "origin/main"):
        if valid(other):
            merge = subprocess.run(["git", "merge-base", other, head],
                                   capture_output=True, text=True)
            if merge.returncode == 0 and merge.stdout.strip():
                return merge.stdout.strip()
    return f"{head}~1" if valid(f"{head}~1") else ""


def added_lines(base: str, head: str) -> Iterable[Tuple[str, int, str]]:
    """``(commit:file, line, text)`` of each line a commit in
    ``start..head`` adds."""
    start = start_of(base, head)
    span = [f"{start}..{head}"] if start else [head]
    log = git("log", "-p", "--no-merges", "--unified=0", "--no-color",
              "--no-ext-diff", "--format=commit %H", *span)
    commit, path, number = "", "", 0
    for line in log.splitlines():
        if line.startswith("commit ") and len(line) == 47:
            commit = line[7:19]
        elif line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("@@"):
            match = re.search(r"\+(\d+)", line)
            number = int(match.group(1)) if match else 0
        elif line.startswith("+") and not line.startswith("+++"):
            yield f"{commit}:{path}", number, line[1:]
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
    for where, number, text in lines:
        scanned += 1
        for name, length in hits(text):
            found += 1
            print(f"scan_keys: {where}:{number}: {name}, {length} "
                  "characters")
    print(f"scan_keys: {scanned} line(s) scanned, {found} key-shaped "
          "string(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

"""Pin the sibling checkout's commit for CI (docs/CI.md, "Pins").

Each repository's CI checks the other out at a pinned commit: AIOS's
``.github/cerebrum-pin`` names Cerebrum's, Cerebrum's
``.github/aios-pin`` names AIOS's. A pin file is ``KEY=value`` lines
only (the workflow appends it to ``$GITHUB_OUTPUT``):

    CEREBRUM_REPOSITORY=RyamL1221/Cerebrum
    CEREBRUM_REF=<40-hex commit>

    python scripts/ci/pin.py cerebrum  # AIOS's pin <- Cerebrum HEAD
    python scripts/ci/pin.py aios      # Cerebrum's pin <- AIOS HEAD
    python scripts/ci/pin.py --check   # both files there, well formed

The pinned commit is the sibling's HEAD, which must be clean (no
tracked change) and on ``origin``'s ``main`` or a ``feature/*`` branch
(after ``fetch --prune``): CI cannot fetch a commit only this machine
has, and GitHub may collect one only a deleted branch held. The
repository is the sibling's ``origin``, as ``owner/name``.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

AIOS = Path(__file__).resolve().parents[2]
CEREBRUM = AIOS.parent / "Cerebrum"
TARGETS = {
    # pin name: (repository pinned, file that pins it, key prefix)
    "cerebrum": (CEREBRUM, AIOS / ".github" / "cerebrum-pin", "CEREBRUM"),
    "aios": (AIOS, CEREBRUM / ".github" / "aios-pin", "AIOS"),
}
LINE = re.compile(r"^[A-Z_]+=[^\s]+$")
SHA = re.compile(r"^[0-9a-f]{40}$")


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def owner_name(url: str) -> str:
    match = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if not match:
        raise ValueError(f"origin is not a GitHub repository: {url}")
    return match.group(1)


def parse(path: Path) -> dict:
    values = {}
    for line in path.read_text().splitlines():
        if not LINE.match(line):
            raise ValueError(f"{path}: not KEY=value: {line!r}")
        key, value = line.split("=", 1)
        values[key] = value
    return values


def check(path: Path, prefix: str) -> None:
    values = parse(path)
    if set(values) != {f"{prefix}_REPOSITORY", f"{prefix}_REF"}:
        raise ValueError(f"{path}: keys {sorted(values)}")
    if not SHA.match(values[f"{prefix}_REF"]):
        raise ValueError(f"{path}: the ref is not a full commit")


LASTING = ("origin/main", "origin/feature/*")


def pin(name: str) -> str:
    repo, path, prefix = TARGETS[name]
    if git(repo, "status", "--porcelain", "--untracked-files=no"):
        raise SystemExit(f"pin: {repo} has tracked changes: commit them")
    head = git(repo, "rev-parse", "HEAD")
    git(repo, "fetch", "-q", "--prune", "origin")
    if not git(repo, "branch", "-r", "--contains", head, "--list",
               *LASTING):
        raise SystemExit(f"pin: {head[:12]} of {repo} is not on origin's "
                         "main or a feature/* branch: push it first")
    repository = owner_name(git(repo, "remote", "get-url", "origin"))
    path.write_text(f"{prefix}_REPOSITORY={repository}\n"
                    f"{prefix}_REF={head}\n")
    check(path, prefix)
    return f"{path}: {repository}@{head[:12]}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("name", nargs="?", choices=sorted(TARGETS))
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    if args.check:
        for name, (_, path, prefix) in TARGETS.items():
            if not path.exists():
                raise SystemExit(f"pin: {path} is missing")
            check(path, prefix)
            print(f"pin: {path} is well formed")
        return 0
    if not args.name:
        parser.error("name a pin, or --check")
    print(f"pin: wrote {pin(args.name)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

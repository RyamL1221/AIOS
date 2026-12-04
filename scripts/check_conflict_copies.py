# Refuses a run while a conflict copy exists under the checkouts.
"""Find conflict copies under the AIOS and Cerebrum checkouts.

A synced folder (iCloud Drive, where the checkouts were until Subtask
20d) keeps a file it could not merge as a copy named with a space and
a number before the extension (``launch 2.py``, ``config.yaml
2.example``, ``index 3``), in the checkouts, their venvs and their
``.git`` directories. A copy is never imported by that name, but it is
an old version of its file beside the current one, and a run started
while one exists records a tree whose state nobody can tell from the
commit. Every benchmark driver runs this first and stops when it finds
one (Subtask 20b).

    python scripts/check_conflict_copies.py [--remove] [ROOT ...]

With no ROOT: this checkout and the sibling ``../Cerebrum``. Exit
status: 0 none found (or all removed), 1 found (each printed), 2 a root
is missing.

``--remove`` deletes each copy whose every file is identical to, or
older than, the same file of its original, and keeps (and reports) any
other: a copy newer than its original, or with a file the original
lacks, may hold work. In a synced folder a reinstall of the Cerebrum
checkout into the venv left such copies of the files it replaced
(Subtask 20b). The checkouts are outside iCloud now (``~/dev/neurips``);
the check stays as every driver's pre-flight, for a tree copied from a
synced folder.
"""
import filecmp
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

AIOS = Path(__file__).resolve().parents[1]
ROOTS = (AIOS, AIOS.parent / "Cerebrum")
# A space, a number of at least 2, then the extension (or nothing).
COPY = re.compile(r"^.+ ([2-9]|[1-9][0-9]+)(\.[^/ ]+)?$")
SKIP_DIRS = {"node_modules"}


def tracked(root: Path) -> set:
    """The files (and submodules and links) git tracks under ``root``,
    joined to ``root`` as given, so they compare with the walk's paths
    whatever the case or the links of the spelling (empty outside a
    repository). A tracked name like ``Figure 2.png`` is a file of the
    repository, not a conflict copy."""
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z"],
            capture_output=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return set()
    return {root / name for name in out.decode().split("\0") if name}


def conflict_copies(root: Path):
    """Every conflict copy under ``root`` (files and directories; a
    copied directory is reported once, not its contents). A file git
    tracks, or a directory holding one, is not one, whatever its name;
    paths are compared resolved, so a relative or linked root is the
    same root."""
    found = []
    root = Path(root).resolve()
    keep = tracked(root)
    # A directory holding a tracked file is the repository's too.
    keep_dirs = {parent for path in keep for parent in path.parents}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in list(dirnames):
            if name in SKIP_DIRS:
                dirnames.remove(name)
            elif Path(dirpath) / name in keep_dirs | keep:
                continue
            elif COPY.match(name):
                found.append(Path(dirpath) / name)
                dirnames.remove(name)
        found += [Path(dirpath) / name for name in filenames
                  if COPY.match(name) and Path(dirpath) / name not in keep]
    return sorted(found)


def original_of(copy: Path) -> Path:
    """The file or directory a copy was made of."""
    match = re.match(r"^(.+) [0-9]+(\.[^/ ]+)?$", copy.name)
    return copy.with_name(match.group(1) + (match.group(2) or ""))


def safe_to_remove(copy: Path) -> bool:
    """Every file of the copy is identical to, or older than, the same
    file of its original."""
    original = original_of(copy)
    if not original.exists():
        return False
    files = ([copy] if copy.is_file() else
             [p for p in copy.rglob("*") if p.is_file()])
    for path in files:
        twin = original / path.relative_to(copy) if copy.is_dir() \
            else original
        if not twin.is_file():
            return False
        if not filecmp.cmp(path, twin, shallow=False) and \
                path.stat().st_mtime > twin.stat().st_mtime:
            return False
    return True


def main(argv=None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    remove = "--remove" in args
    args = [arg for arg in args if arg != "--remove"]
    roots = [Path(arg) for arg in args] or list(ROOTS)
    missing = [root for root in roots if not root.is_dir()]
    if missing:
        for root in missing:
            print(f"conflict copies: no such directory: {root}",
                  file=sys.stderr)
        return 2
    copies = [copy for root in roots for copy in conflict_copies(root)]
    if remove:
        kept = []
        for copy in copies:
            if safe_to_remove(copy):
                shutil.rmtree(copy) if copy.is_dir() else copy.unlink()
            else:
                kept.append(copy)
        print(f"conflict copies: removed {len(copies) - len(kept)} "
              "(identical to or older than their originals)",
              file=sys.stderr)
        copies = kept
    for copy in copies:
        print(f"conflict copy: {copy}", file=sys.stderr)
    if copies:
        print(f"conflict copies: {len(copies)} found; remove them (each "
              "is an old version of its file) before a run",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

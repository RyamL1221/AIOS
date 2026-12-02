# Refuses a run while an iCloud conflict copy exists under the checkouts.
"""Find iCloud conflict copies under the AIOS and Cerebrum checkouts.

iCloud keeps a file it could not merge as a copy named with a space and
a number before the extension (``launch 2.py``, ``config.yaml
2.example``, ``index 3``), in the checkouts, their venvs and their
``.git`` directories. A copy is never imported by that name, but it is
an old version of its file beside the current one, and a run started
while one exists records a tree whose state nobody can tell from the
commit. Every benchmark driver runs this first and stops when it finds
one (Subtask 20b).

    python scripts/check_conflict_copies.py [ROOT ...]

With no ROOT: this checkout and the sibling ``../Cerebrum``. Exit
status: 0 none found, 1 found (each printed), 2 a root is missing.
"""
import os
import re
import sys
from pathlib import Path

AIOS = Path(__file__).resolve().parents[1]
ROOTS = (AIOS, AIOS.parent / "Cerebrum")
# A space, a number of at least 2, then the extension (or nothing).
COPY = re.compile(r"^.+ ([2-9]|[1-9][0-9]+)(\.[^/ ]+)?$")
SKIP_DIRS = {"node_modules"}


def conflict_copies(root: Path):
    """Every conflict copy under ``root`` (files and directories; a
    copied directory is reported once, not its contents)."""
    found = []
    for dirpath, dirnames, filenames in os.walk(root):
        for name in list(dirnames):
            if name in SKIP_DIRS:
                dirnames.remove(name)
            elif COPY.match(name):
                found.append(Path(dirpath) / name)
                dirnames.remove(name)
        found += [Path(dirpath) / name for name in filenames
                  if COPY.match(name)]
    return sorted(found)


def main(argv=None) -> int:
    roots = [Path(arg) for arg in (argv if argv is not None
                                   else sys.argv[1:])] or list(ROOTS)
    missing = [root for root in roots if not root.is_dir()]
    if missing:
        for root in missing:
            print(f"conflict copies: no such directory: {root}",
                  file=sys.stderr)
        return 2
    copies = [copy for root in roots for copy in conflict_copies(root)]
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

"""No benchmark run starts while an iCloud conflict copy exists under
the checkouts (Subtask 20b): ``scripts/check_conflict_copies.py`` finds
them, and every driver runs it before anything else and stops on one."""
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from scripts.check_conflict_copies import (  # noqa: E402
    conflict_copies,
    main,
)

DRIVERS = sorted(
    path for path in (ROOT / "scripts").glob("run_*.sh")
    if re.search(r"run_evaluation|uvicorn", path.read_text())
)


@pytest.mark.parametrize("name", [
    "launch 2.py", "config.yaml 2.example", "index 3", "requirements 2.txt",
    "3db207b8bc6be212 2", "notes 12.md",
])
def test_a_copy_is_found(tmp_path, name):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / name).write_text("x")
    assert [p.name for p in conflict_copies(tmp_path)] == [name]
    assert main([str(tmp_path)]) == 1


def test_a_copied_directory_is_reported_once(tmp_path):
    copy = tmp_path / ".venv" / "chromadb 2"
    (copy / "sub").mkdir(parents=True)
    (copy / "sub" / "a.py").write_text("x")
    assert conflict_copies(tmp_path) == [copy]


@pytest.mark.parametrize("name", [
    "launch.py", "python3.11", "test_v2.py", "chroma 1.py", "a b.py",
    "pg16b", "s15b2",
])
def test_ordinary_names_are_not_copies(tmp_path, name):
    (tmp_path / name).write_text("x")
    assert conflict_copies(tmp_path) == []
    assert main([str(tmp_path)]) == 0


def test_a_missing_root_is_an_error(tmp_path):
    assert main([str(tmp_path / "nope")]) == 2


def test_there_are_drivers():
    assert len(DRIVERS) >= 10


@pytest.mark.parametrize("driver", DRIVERS, ids=lambda p: p.name)
def test_every_driver_checks_first_and_stops_on_a_copy(driver):
    lines = driver.read_text().splitlines()
    (check,) = [n for n, line in enumerate(lines)
                if "scripts/check_conflict_copies.py" in line]
    # Exactly this line: not commented out, no root (both checkouts),
    # no --remove (a pre-flight refuses; it deletes nothing).
    assert lines[check] == (
        '"$AIOS/.venv/bin/python" "$AIOS/scripts/check_conflict_copies.py"'
        ' || exit 1')
    first_run = next(n for n, line in enumerate(lines)
                     if not line.lstrip().startswith("#")
                     and re.search(r"run_evaluation|uvicorn|pip install",
                                   line))
    assert check < first_run


def test_the_driver_stops_before_starting_anything(tmp_path):
    """The check's exit status stops the shell: run the driver's lines
    up to the check, with a copy present, under bash."""
    driver = (ROOT / "scripts" / "run_bench_v2.sh").read_text().splitlines()
    (check,) = [n for n, line in enumerate(driver)
                if "check_conflict_copies.py" in line]
    script = tmp_path / "head.sh"
    copy_root = tmp_path / "tree"
    (copy_root / "x").mkdir(parents=True)
    (copy_root / "x" / "a 2.py").write_text("x")
    script.write_text(
        f'AIOS="{ROOT}"\n'
        f'"$AIOS/.venv/bin/python" "$AIOS/scripts/check_conflict_copies.py"'
        f' "{copy_root}" || exit 1\necho reached\n')
    run = subprocess.run(["bash", str(script)], capture_output=True,
                         text=True)
    assert run.returncode == 1 and "reached" not in run.stdout


def test_remove_deletes_identical_and_older_copies_only(tmp_path):
    import os

    (tmp_path / "a.py").write_text("new")
    (tmp_path / "a 2.py").write_text("old")
    os.utime(tmp_path / "a 2.py", (1, 1))              # older: removed
    (tmp_path / "b.py").write_text("same")
    (tmp_path / "b 2.py").write_text("same")           # identical: removed
    (tmp_path / "c.py").write_text("old")
    os.utime(tmp_path / "c.py", (1, 1))
    (tmp_path / "c 2.py").write_text("newer work")     # newer: kept
    (tmp_path / "d 2.py").write_text("no original")    # kept
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "m.py").write_text("x")
    (tmp_path / "pkg 2").mkdir()
    (tmp_path / "pkg 2" / "m.py").write_text("x")       # identical dir
    assert main(["--remove", str(tmp_path)]) == 1
    assert sorted(p.name for p in conflict_copies(tmp_path)) == [
        "c 2.py", "d 2.py"]
    assert (tmp_path / "a.py").read_text() == "new"


def test_a_tracked_file_named_like_a_copy_is_not_one(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "Figure.png").write_text("new")
    (tmp_path / "Figure 2.png").write_text("old figure")
    subprocess.run(["git", "-C", str(tmp_path), "add", "Figure 2.png"],
                   check=True)
    (tmp_path / "launch 2.py").write_text("x")
    assert [p.name for p in conflict_copies(tmp_path)] == ["launch 2.py"]
    main(["--remove", str(tmp_path)])
    assert (tmp_path / "Figure 2.png").exists()


def test_a_tracked_directory_or_a_relative_root_keeps_tracked_files(
        tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "figs").mkdir()
    (tmp_path / "figs" / "a.txt").write_text("new")
    (tmp_path / "figs 2").mkdir()
    (tmp_path / "figs 2" / "a.txt").write_text("old")
    (tmp_path / "Figure 2.png").write_text("x")
    subprocess.run(["git", "-C", str(tmp_path), "add", "figs 2/a.txt",
                    "Figure 2.png"], check=True)
    monkeypatch.chdir(tmp_path)
    assert conflict_copies(Path(".")) == []
    main(["--remove", "."])
    assert (tmp_path / "figs 2" / "a.txt").exists()


def test_a_root_spelled_in_another_case_keeps_tracked_files(tmp_path):
    repo = tmp_path / "Repo"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "Figure.png").write_text("new")
    (repo / "Figure 2.png").write_text("old")
    subprocess.run(["git", "-C", str(repo), "add", "Figure 2.png"],
                   check=True)
    other = tmp_path / "repo"
    if not other.exists():  # a case-sensitive file system
        pytest.skip("the file system tells the two spellings apart")
    assert conflict_copies(other) == []
    main(["--remove", str(other)])
    assert (repo / "Figure 2.png").exists()


def test_with_no_root_both_checkouts_are_checked(monkeypatch):
    import scripts.check_conflict_copies as module
    seen = []
    monkeypatch.setattr(module, "conflict_copies",
                        lambda root: seen.append(Path(root)) or [])
    assert module.main([]) == 0
    assert seen == [ROOT, ROOT.parent / "Cerebrum"]


def test_a_copy_inside_a_copied_directory_is_reported_once(tmp_path):
    copy = tmp_path / "pkg 2"
    copy.mkdir()
    (copy / "a 2.py").write_text("x")
    assert conflict_copies(tmp_path) == [copy]


def test_remove_keeps_a_copied_directory_with_a_file_its_original_lacks(
        tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x")
    copy = tmp_path / "pkg 2"
    copy.mkdir()
    (copy / "a.py").write_text("x")
    (copy / "extra.py").write_text("work")
    assert main(["--remove", str(tmp_path)]) == 1
    assert (copy / "extra.py").exists()

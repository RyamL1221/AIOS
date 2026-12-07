"""scripts/backup_records.sh (NeurIPS Subtask 20d): one dated,
key-scanned tar.gz of repo-artifacts/, Cerebrum results/ and the human
rating runs, with its SHA256, keeping the newest five."""
import hashlib
import os
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

AIOS = Path(__file__).resolve().parents[2]
SCRIPT = AIOS / "scripts" / "backup_records.sh"
KEY = "azure-test-key-0123456789abcdef"
NAME = "neurips-records-"


def _secret_named(name: str) -> bool:
    sys.path.insert(0, str(AIOS))
    from aios.utils.redact import is_secret_key
    return is_secret_key(name.lower())


@pytest.fixture
def tree(tmp_path):
    """Two sources, a kernel checkout whose .env and config.yaml hold no
    key, and an environment whose only key is the synthetic one."""
    artifacts = tmp_path / "neurips" / "repo-artifacts"
    results = tmp_path / "neurips" / "Cerebrum" / "results"
    (artifacts / "AIOS" / "run1").mkdir(parents=True)
    (artifacts / "AIOS" / "run1" / "kernel.log").write_text("INFO ok\n")
    results.mkdir(parents=True)
    (results / "cell.json").write_text('{"score": 4}\n')
    human = tmp_path / "neurips" / "Cerebrum" / "benchmarks" / \
        "human_rating" / "runs"
    (human / "r1").mkdir(parents=True)
    (human / "r1" / "ratings.json").write_text("[]\n")
    root = tmp_path / "checkout"
    (root / "aios" / "config").mkdir(parents=True)
    (root / ".env").write_text("")
    (root / "aios" / "config" / "config.yaml").write_text("memory: {}\n")
    env = {k: v for k, v in os.environ.items() if not _secret_named(k)}
    env.update(BASE=str(tmp_path / "neurips"), ARTIFACTS=str(artifacts),
               RESULTS=str(results), HUMAN_RATING=str(human),
               KEY_ROOT=str(root), PYTHON=sys.executable,
               FAKE_SERVICE_API_KEY=KEY)
    dest = tmp_path / "backups"

    def run(*extra_env):
        return subprocess.run(["bash", str(SCRIPT), str(dest)],
                              env={**env, **dict(extra_env)},
                              capture_output=True, text=True)
    run.human = human
    return artifacts, results, dest, run


def backups(dest: Path) -> list:
    return sorted(p.name for p in dest.glob(NAME + "*.tar.gz"))


def test_a_clean_tree_is_archived_with_its_sha256(tree):
    _, _, dest, run = tree
    done = run()
    assert done.returncode == 0, done.stderr
    [name] = backups(dest)
    archive = dest / name
    with tarfile.open(archive) as tar:
        members = set(tar.getnames())
    assert "repo-artifacts/AIOS/run1/kernel.log" in members
    assert "Cerebrum/results/cell.json" in members
    assert "Cerebrum/benchmarks/human_rating/runs/r1/ratings.json" \
        in members
    digest, listed = (dest / f"{name}.sha256").read_text().split()
    assert listed == name
    assert digest == hashlib.sha256(archive.read_bytes()).hexdigest()
    assert not list(dest.glob(".*partial"))


def test_a_key_in_either_source_writes_nothing(tree):
    artifacts, results, dest, run = tree
    for leak in (artifacts / "AIOS" / "run1" / "trace.log",
                 results / "error.txt", run.human / "r1" / "notes.txt"):
        leak.write_text(f"AuthenticationError: key {KEY} invalid\n")
        done = run()
        assert done.returncode == 2
        assert leak.name in done.stderr
        assert KEY not in done.stdout + done.stderr
        assert not dest.exists() or not any(dest.iterdir())
        leak.unlink()


def test_a_key_in_a_compressed_file_is_found(tree):
    import gzip
    artifacts, _, dest, run = tree
    with gzip.open(artifacts / "AIOS" / "run1" / "old.log.gz", "wt") as f:
        f.write(f"key={KEY}\n")
    assert run().returncode == 2
    assert not dest.exists() or not any(dest.iterdir())


def test_only_the_newest_five_are_kept(tree):
    _, _, dest, run = tree
    dest.mkdir()
    old = [f"{NAME}2026010{i}-120000.tar.gz" for i in range(1, 7)]
    for name in old:
        (dest / name).write_bytes(b"old")
        (dest / f"{name}.sha256").write_text(f"x  {name}\n")
    (dest / "notes.txt").write_text("not a backup\n")
    assert run().returncode == 0
    kept = backups(dest)
    assert len(kept) == 5
    assert kept[:4] == old[2:]  # the four newest old ones
    assert kept[4] > old[-1]  # and today's
    assert not (dest / f"{old[0]}.sha256").exists()
    assert (dest / "notes.txt").exists()


def test_a_missing_source_is_an_error(tree):
    _, results, dest, run = tree
    done = run(("RESULTS", str(results.parent / "nope")))
    assert done.returncode == 1
    assert "no such directory" in done.stderr


def test_the_human_rating_runs_are_required(tree):
    _, _, dest, run = tree
    done = run(("HUMAN_RATING", str(run.human.parent / "nope")))
    assert done.returncode == 1
    assert "no such directory" in done.stderr


def test_the_archive_is_scanned_before_it_reaches_dest(tree, tmp_path):
    """While the archive is scanned, DEST (a synced folder) holds
    nothing of it."""
    _, _, dest, run = tree
    wrapper = tmp_path / "python"
    wrapper.write_text(
        "#!/bin/bash\n"
        'for a in "$@"; do case "$a" in *neurips-records-*)\n'
        f'  if [ -n "$(ls -A {dest} 2>/dev/null)" ]; then exit 3; fi ;;\n'
        "esac; done\n"
        f'exec {sys.executable} "$@"\n')
    wrapper.chmod(0o755)
    done = run(("PYTHON", str(wrapper)))
    assert done.returncode == 0, done.stderr
    assert backups(dest)


def test_a_key_the_archive_scan_finds_writes_nothing(tree, tmp_path):
    """The second scan, of the archive as written, refuses on its own:
    here the first scan of the sources is skipped."""
    artifacts, _, dest, run = tree
    (artifacts / "AIOS" / "run1" / "trace.log").write_text(f"key {KEY}\n")
    wrapper = tmp_path / "python"
    wrapper.write_text(
        "#!/bin/bash\n"
        'for a in "$@"; do case "$a" in *neurips-records-*)\n'
        f'  exec {sys.executable} "$@" ;;\n'
        "esac; done\n"
        "exit 0\n")
    wrapper.chmod(0o755)
    done = run(("PYTHON", str(wrapper)))
    assert done.returncode == 2
    assert not dest.exists() or not any(dest.iterdir())


@pytest.mark.parametrize("keep", ["0", "x"])
def test_keep_must_be_a_positive_integer(tree, keep):
    _, _, dest, run = tree
    done = run(("KEEP", keep))
    assert done.returncode == 1
    assert "KEEP" in done.stderr


def test_a_source_outside_base_is_an_error(tree, tmp_path):
    _, _, dest, run = tree
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    done = run(("RESULTS", str(outside)))
    assert done.returncode == 1
    assert "is not under" in done.stderr

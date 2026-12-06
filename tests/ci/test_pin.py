"""scripts/ci/pin.py: the pin files CI reads (docs/CI.md, "Pins")."""
import pytest

from scripts.ci.pin import TARGETS, check, owner_name, parse

SHA = "4c419e41ac5c1f2ab71621d9740ebcd3b643d941"


@pytest.mark.parametrize("url", [
    "https://github.com/RyamL1221/Cerebrum",
    "https://github.com/RyamL1221/Cerebrum.git",
    "git@github.com:RyamL1221/Cerebrum.git",
])
def test_owner_name_reads_any_github_remote(url):
    assert owner_name(url) == "RyamL1221/Cerebrum"


def test_a_pin_file_is_two_key_value_lines(tmp_path):
    path = tmp_path / "cerebrum-pin"
    path.write_text("CEREBRUM_REPOSITORY=RyamL1221/Cerebrum\n"
                    f"CEREBRUM_REF={SHA}\n")
    assert parse(path)["CEREBRUM_REF"] == SHA
    check(path, "CEREBRUM")


@pytest.mark.parametrize("text", [
    "# a comment\nCEREBRUM_REPOSITORY=a/b\nCEREBRUM_REF=" + SHA + "\n",
    "CEREBRUM_REPOSITORY=a/b\nCEREBRUM_REF=main\n",
    "CEREBRUM_REF=" + SHA + "\n",
])
def test_a_malformed_pin_is_refused(tmp_path, text):
    path = tmp_path / "pin"
    path.write_text(text)
    with pytest.raises(ValueError):
        check(path, "CEREBRUM")


def test_the_committed_pins_are_well_formed():
    """AIOS's pin, and Cerebrum's when the sibling checkout is there."""
    _, path, prefix = TARGETS["cerebrum"]
    check(path, prefix)
    _, path, prefix = TARGETS["aios"]
    if path.exists():
        check(path, prefix)


def test_pin_refuses_a_dirty_or_unlasting_head(tmp_path, monkeypatch):
    """A pin names a clean HEAD on origin's main or a feature/* branch:
    not one only a throwaway branch holds, nor a dirty tree."""
    import subprocess

    from scripts.ci import pin as pin_module

    def git(where, *args):
        subprocess.run(["git", "-C", str(where), *args], check=True,
                       capture_output=True)
    bare, work = tmp_path / "origin.git", tmp_path / "work"
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    subprocess.run(["git", "clone", "-q", str(bare), str(work)], check=True,
                   capture_output=True)
    git(work, "config", "user.email", "ci@example.invalid")
    git(work, "config", "user.name", "ci")
    (work / "a.txt").write_text("a\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "one")
    git(work, "push", "-q", "origin", "HEAD:refs/heads/ci/throwaway")
    out = tmp_path / "pin"
    monkeypatch.setitem(pin_module.TARGETS, "cerebrum",
                        (work, out, "CEREBRUM"))
    monkeypatch.setattr(pin_module, "owner_name", lambda url: "o/r")
    with pytest.raises(SystemExit, match="feature"):
        pin_module.pin("cerebrum")
    git(work, "push", "-q", "origin", "HEAD:refs/heads/feature/x")
    (work / "a.txt").write_text("changed\n")
    with pytest.raises(SystemExit, match="tracked changes"):
        pin_module.pin("cerebrum")
    git(work, "checkout", "-q", "a.txt")
    pin_module.pin("cerebrum")
    assert parse(out)["CEREBRUM_REPOSITORY"] == "o/r"

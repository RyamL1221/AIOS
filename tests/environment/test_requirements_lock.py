"""The kernel's venv is the one ``requirements-lock.txt`` pins (NeurIPS
Subtask 20d).

``requirements.txt`` names the packages the kernel asks for and pins a
few of them; a venv built from it alone takes whatever versions the
index serves that day. The lock is every package of the venv that ran
Subtask 20b, at its version, so a venv built from it (``--no-deps``: the
set is installed as recorded, not resolved again) is the one the
recorded runs used. The Cerebrum SDK is not in it: it is installed from
the sibling checkout (docs/DEV_STATUS.md, rule 4).

What is compared: the names and versions of the distributions in the
venv's site-packages, read from their metadata, against the lock; not
their files (a wheel of the same version built for another platform
passes, and so does PyTorch's CPU wheel, whose version adds the local
label ``+cpu``, which CI installs on Linux: docs/CI.md), and for the
local installs only that they are there.
"""
import importlib.metadata
import json
import sysconfig
from pathlib import Path

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[2]
LOCK = ROOT / "requirements-lock.txt"

# The SDK, a copy of the sibling Cerebrum checkout.
LOCAL = {"aios-agent-sdk"}
REQUIREMENTS = ("requirements.txt",)
REBUILD = ("Rebuild the venv: .venv/bin/python -m pip install --no-deps "
           "-r requirements-lock.txt; then .venv/bin/python -m pip "
           "install ../Cerebrum --no-deps --force-reinstall")


def lines(path):
    """A requirements file's entries, comments and blank lines left
    out."""
    for line in path.read_text().splitlines():
        line = line.split(" #")[0].strip()
        if line and not line.startswith("#"):
            yield line


def locked():
    """The lock as ``({name: version}, {name: url})``."""
    pins, direct = {}, {}
    for line in lines(LOCK):
        if " @ " in line:
            name, url = line.split(" @ ", 1)
            direct[canonicalize_name(name)] = url.strip()
        else:
            name, version = line.split("==")
            pins[canonicalize_name(name)] = version.strip()
    return pins, direct


# The local labels read as a build of the locked release: PyTorch's
# CPU wheel, which CI installs on Linux (docs/CI.md).
BUILDS = {("torch", "cpu")}


def release(version: str, name: str = "torch") -> str:
    """The locked release a version is a build of: ``2.11.0+cpu`` of
    torch is ``2.11.0``; any other label is kept, so it differs."""
    parsed = Version(version)
    if (canonicalize_name(name), parsed.local) in BUILDS:
        return parsed.public
    return version


def installed():
    """The venv's own distributions (its site-packages, not the working
    directory's metadata) as ``{name: [versions]}``."""
    found = {}
    purelib = sysconfig.get_paths()["purelib"]
    for dist in importlib.metadata.distributions(path=[purelib]):
        found.setdefault(canonicalize_name(dist.metadata["Name"]),
                         []).append(dist.version)
    return found


def test_the_lock_pins_every_entry_and_names_no_local_path():
    pins, direct = locked()
    assert len(pins) > 100
    for line in lines(LOCK):
        assert "==" in line or " @ git+https://" in line, line
        assert "file:" not in line and not line.startswith("-e"), line
    assert set(direct) == {"agentic-memory"}
    assert not set(pins) & LOCAL


def test_the_venv_holds_the_locked_versions_and_nothing_else():
    pins, direct = locked()
    have = installed()
    wrong = {name: (have.get(name), version)
             for name, version in pins.items()
             if [release(v, name) for v in have.get(name) or []]
             != [version]}
    assert not wrong, f"(installed, locked) differ: {wrong}. {REBUILD}"
    extra = set(have) - set(pins) - set(direct) - LOCAL
    assert not extra, (
        f"installed but not in requirements-lock.txt: {sorted(extra)}. "
        "Add them to the lock (pip freeze --all) or remove them.")
    assert set(direct) <= set(have), REBUILD
    assert LOCAL <= set(have), REBUILD


def test_a_direct_reference_is_installed_from_its_commit():
    _, direct = locked()
    for name, url in direct.items():
        commit = url.rsplit("@", 1)[1]
        dist = importlib.metadata.distribution(name)
        info = json.loads(dist.read_text("direct_url.json"))
        assert info["vcs_info"]["commit_id"] == commit, name


def test_the_lock_satisfies_the_requirements_files():
    """A pin of a requirements file that the lock contradicts would
    build another venv than the one the recorded runs used."""
    pins, direct = locked()
    problems = []
    for name in REQUIREMENTS:
        for line in lines(ROOT / name):
            if line.startswith("git+"):
                continue  # the SDK, from the sibling checkout
            try:
                requirement = Requirement(line)
            except InvalidRequirement:
                problems.append(f"{name}: cannot read {line!r}")
                continue
            key = canonicalize_name(requirement.name)
            if requirement.url:
                if direct.get(key) != requirement.url:
                    problems.append(f"{name}: {line} is not the lock's "
                                    f"{direct.get(key)}")
            elif key not in pins:
                problems.append(f"{name}: {requirement.name} is not locked")
            elif not requirement.specifier.contains(pins[key],
                                                    prereleases=True):
                problems.append(f"{name}: {line} excludes the locked "
                                f"{pins[key]}")
    assert not problems, problems


def test_only_torchs_cpu_label_is_a_build_of_the_locked_release():
    assert release("2.11.0+cpu", "torch") == "2.11.0"
    assert release("2.11.0", "torch") == "2.11.0"
    assert release("2.11.1+cpu", "torch") != "2.11.0"
    assert release("2.11.0+cu126", "torch") != "2.11.0"
    assert release("1.2.3+cpu", "numpy") != "1.2.3"

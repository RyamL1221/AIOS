"""The kernel's package can be installed into another environment
(NeurIPS Subtask 20d): ``pyproject.toml`` lets Cerebrum's venv install
this checkout as an editable install (``pip install --no-deps -e
../AIOS``) and import ``aios`` by name.

It packages ``aios`` and nothing else: the checkout's ``tests`` and
``scripts`` are regular packages too, and exposed in Cerebrum's venv
they would replace Cerebrum's own ``tests``. It declares no dependency:
the kernel's are ``requirements.txt``, pinned in ``requirements-lock.txt``,
and installing this package must never change a venv's pins.
"""
from pathlib import Path

import pytest

tomllib = pytest.importorskip("tomllib")  # Python 3.11

ROOT = Path(__file__).resolve().parents[2]


def project():
    return tomllib.loads((ROOT / "pyproject.toml").read_text())


def test_the_package_is_aios_and_nothing_else_of_the_checkout():
    found = project()["tool"]["setuptools"]["packages"]["find"]
    assert found == {"include": ["aios", "aios.*"]}
    assert (ROOT / "tests" / "__init__.py").is_file()  # why it matters


def test_installing_the_package_changes_no_pin():
    declared = project()["project"]
    assert declared["dependencies"] == []
    assert "optional-dependencies" not in declared
    assert "dynamic" not in declared


def test_the_build_is_setuptools():
    """Its editable install maps the named package through a finder and
    puts no directory of the checkout on the import path; a path file
    naming the checkout's root would expose ``tests`` and ``scripts``."""
    build = project()["build-system"]
    assert build["build-backend"] == "setuptools.build_meta"
    assert "package-dir" not in project()["tool"]["setuptools"]


def test_uv_does_not_manage_the_checkout():
    """With a ``[project]`` table and no ``managed = false``, ``uv sync``
    in the checkout would sync the venv to this package's dependency
    list, which is empty: it would uninstall the kernel's packages."""
    assert project()["tool"]["uv"] == {"managed": False}


"""The kernel's tombstones persist by default, outside iCloud (Subtask
20b, G17; docs/GUARANTEES.md, "Triage").

Without ``memory.tombstones_path`` they used to live in memory, and a
restart lost every forget. Now an absent key means
``~/.aios_state/tombstones.sqlite`` (``AIOS_STATE_DIR`` moves the
directory; the suite's conftest points it at a temporary one), the key
``memory`` keeps them in memory, and the startup log names the file and
warns when it is in an iCloud folder. The test-only ``in-memory``
provider keeps its tombstones in memory, as it keeps its rows.
"""
import logging
import os
from unittest.mock import patch

import pytest

from aios.memory.manager import MemoryManager, default_tombstones_path
from aios.memory.providers.in_house import InHouseProvider
from tests.modules.memory.test_forget_kernel import statement
from tests.modules.memory.test_list_and_delete import request

USER = "alice"


def manager_for(memory_config, provider="mem0"):
    """A real MemoryManager whose provider type is ``provider`` but whose
    store is the in-memory one (so nothing else is opened)."""
    with patch("aios.memory.manager.global_config") as config, \
            patch("aios.memory.manager.ProviderFactory.create",
                  return_value=InHouseProvider()):
        config.get_memory_config.return_value = {
            "provider": provider, **memory_config}
        config.get_storage_config.return_value = {}
        return MemoryManager()


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("AIOS_STATE_DIR", str(tmp_path / "state"))
    return tmp_path / "state"


def test_the_default_file_is_under_the_state_directory(state_dir):
    assert default_tombstones_path() == str(state_dir / "tombstones.sqlite")


def test_the_default_without_a_state_directory_is_in_the_home(monkeypatch):
    monkeypatch.delenv("AIOS_STATE_DIR", raising=False)
    path = default_tombstones_path()
    assert path == os.path.expanduser("~/.aios_state/tombstones.sqlite")
    assert "Mobile Documents" not in path


def test_without_the_key_a_forget_survives_a_restart(state_dir, caplog):
    with caplog.at_level(logging.INFO, logger="aios.memory.manager"):
        first = manager_for({})
    assert first.tombstones_path == str(state_dir / "tombstones.sqlite")
    assert first.tombstones_path in caplog.text
    request(first, "profile_agent", "add_memory",
            content="My lawyer is Greta Sandvik.",
            metadata={"user_id": USER, **statement("lawyer",
                                                   "Greta Sandvik")})
    assert request(first, "profile_agent", "forget_memory",
                   user_id=USER, fact_key="lawyer").success
    restarted = manager_for({})
    assert restarted.tombstones.forms(USER)


def test_memory_keeps_them_in_memory(state_dir):
    manager = manager_for({"tombstones_path": "memory"})
    assert manager.tombstones_path is None
    assert not state_dir.exists()


def test_a_tilde_path_is_expanded(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    manager = manager_for({"tombstones_path": "~/x/t.sqlite"})
    assert manager.tombstones_path == str(tmp_path / "x" / "t.sqlite")


def test_a_path_in_an_icloud_folder_is_warned_about(tmp_path, caplog):
    path = tmp_path / "Library" / "Mobile Documents" / "t.sqlite"
    with caplog.at_level(logging.WARNING, logger="aios.memory.manager"):
        manager_for({"tombstones_path": str(path)})
    assert "iCloud" in caplog.text


def test_the_test_provider_keeps_its_tombstones_in_memory(state_dir):
    manager = manager_for({}, provider="in-memory")
    assert manager.tombstones_path is None

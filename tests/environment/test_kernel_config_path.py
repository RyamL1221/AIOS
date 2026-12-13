"""``AIOS_KERNEL_CONFIG`` names the kernel's config file (Subtask 23a:
two grid jobs at once each have their own; docs/FULL_GRID.md, "On
iLab"). Without it the checkout's ``aios/config/config.yaml``."""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE = ("from aios.config.config_manager import config; "
        "print(config.config_path); print(config.config['memory'])")


def load(**env):
    return subprocess.run(
        [sys.executable, "-c", CODE], cwd=ROOT, capture_output=True,
        text=True, env={**{k: v for k, v in os.environ.items()
                           if k != "AIOS_KERNEL_CONFIG"}, **env})


def test_the_named_file_is_the_one_loaded(tmp_path):
    mine = tmp_path / "config.yaml"
    mine.write_text("memory: {provider: mine}\n")
    done = load(AIOS_KERNEL_CONFIG=str(mine))
    assert done.stdout.splitlines() == [str(mine), "{'provider': 'mine'}"], (
        done.stderr[-500:])


def test_a_missing_named_file_is_no_reason_to_read_another(tmp_path):
    done = load(AIOS_KERNEL_CONFIG=str(tmp_path / "gone.yaml"))
    assert done.returncode and "gone.yaml" in done.stderr


def test_without_it_the_checkouts(tmp_path):
    checkouts = ROOT / "aios" / "config" / "config.yaml"
    done = load()
    if checkouts.exists():
        assert done.stdout.splitlines()[0] == str(checkouts)
    else:
        assert str(checkouts) in done.stderr

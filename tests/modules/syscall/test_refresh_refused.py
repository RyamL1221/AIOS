"""``/core/refresh`` is refused while memory is served (Subtask 20b,
G12; docs/GUARANTEES.md, "Triage").

A refresh built a second set of components while the routes kept the
first: two memory threads on one queue, two barriers, two quotas, and
without a tombstone path two tombstone stores. It now answers 409,
asking for a restart, before it reloads anything; ``/core/config/update``
still saves the key and answers the same. The CLI's ``aios refresh``
prints the restart message and does not fail on it.
"""
import ast
import asyncio
import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException, Request

from tests.modules.syscall.test_v2_requests import LAUNCH


def compiled(names, **names_in_scope):
    tree = ast.parse(LAUNCH.read_text())
    nodes = [n for n in tree.body if getattr(n, "name", None) in names]
    assert {n.name for n in nodes} == set(names)
    for node in nodes:
        node.decorator_list = []
    namespace = {
        "__name__": "launch_under_test",
        "Request": Request, "HTTPException": HTTPException,
        "logger": logging.getLogger("launch_under_test"),
        "traceback": __import__("traceback"),
        "redact_secrets": lambda value: value,
        **names_in_scope,
    }
    exec(compile(ast.Module(body=nodes, type_ignores=[]), str(LAUNCH),
                 "exec"), namespace)
    return namespace


def stub_config():
    return SimpleNamespace(config={"api_keys": {"openai": ""}},
                           save_config=MagicMock(), refresh=MagicMock())


def test_a_refresh_is_refused_while_memory_is_served():
    config, restart = stub_config(), MagicMock()
    ns = compiled(["refresh_configuration"], config=config,
                  restart_kernel=restart,
                  active_components={"memory": object()})
    with pytest.raises(HTTPException) as refused:
        asyncio.run(ns["refresh_configuration"]())
    assert refused.value.status_code == 409
    assert "restart the kernel" in refused.value.detail.lower()
    restart.assert_not_called()
    config.refresh.assert_not_called()


def test_a_refresh_without_memory_still_restarts():
    config, restart = stub_config(), MagicMock()
    ns = compiled(["refresh_configuration"], config=config,
                  restart_kernel=restart,
                  active_components={"memory": None})
    assert asyncio.run(ns["refresh_configuration"]())["status"] == "success"
    restart.assert_called_once()


def test_a_config_update_saves_the_key_and_asks_for_a_restart():
    config, restart = stub_config(), MagicMock()
    ns = compiled(["refresh_configuration", "update_config"],
                  config=config, restart_kernel=restart,
                  active_components={"memory": object()})

    class Body:
        async def json(self):
            return {"provider": "openai", "api_key": "k" * 20}

    with pytest.raises(HTTPException) as refused:
        asyncio.run(ns["update_config"](Body()))
    assert refused.value.status_code == 409
    assert "saved" in refused.value.detail
    config.save_config.assert_called_once()
    restart.assert_not_called()


def test_the_cli_prints_the_restart_message_on_409(capsys):
    from aios.utils.commands import launch as cli

    reply = MagicMock(status_code=409, text="{}")
    reply.json.return_value = {"detail": "restart the kernel"}
    with patch.object(cli.requests, "post", return_value=reply), \
            patch.object(cli.config, "refresh"):
        cli.handle_refresh_command()
    out = capsys.readouterr().out
    assert "Restart the kernel" in out
    assert "Failed" not in out and "Error" not in out


def test_the_shell_callers_handle_409():
    from pathlib import Path

    root = LAUNCH.parent.parent
    for script in ("install/install.sh", "scripts/run_agent.sh"):
        text = (root / script).read_text()
        assert "core/refresh" in text
        assert "409" in text and "restart the kernel" in text.lower(), (
            script)


def status_branch(text):
    """The ``if [ "$STATUS" = ... ]`` block of a shell caller, to its
    ``fi`` at the same indentation."""
    import re

    match = re.search(r'(?m)^( *)if \[ "\$STATUS" = .*?^\1fi$', text,
                      re.S)
    assert match, "no STATUS branch"
    return match.group(0)


@pytest.mark.parametrize("script",
                         ["install/install.sh", "scripts/run_agent.sh"])
def test_a_shell_caller_says_restart_on_409_only(script):
    import subprocess

    branch = status_branch((LAUNCH.parent.parent / script).read_text())
    for status, restart in (("409", True), ("200", False)):
        out = subprocess.run(["bash", "-c", f"STATUS={status}\n{branch}"],
                             capture_output=True, text=True, check=True)
        assert ("restart the kernel" in out.stdout.lower()) is restart, (
            script, status, out.stdout)

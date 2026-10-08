"""Memory operations over the HTTP ``/query`` route (Subtask 13).

``SyscallExecutor.execute_request`` had no branch for
``retrieve_memory_raw``: the request fell through to ``None`` and the
route answered HTTP 200 with body ``null``. The profile and task agents
use that operation for their upsert existence check, read ``null`` as
"nothing stored", and created a new memory every interaction.

These tests post to a FastAPI route that builds the ``MemoryQuery``
and calls the real ``SyscallExecutor.execute_request`` exactly as the
memory branch of ``runtime/launch.py``'s ``/query`` handler does.
``runtime.launch`` itself is not imported: importing it starts the whole
kernel. Only the queue/scheduler hop
(``SyscallExecutor._execute_syscall``) is replaced. The real route is
covered end to end by the smoke suite's upsert check.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_memory_query_dispatch.py
"""
from __future__ import annotations

import os
import sys
import unittest
from unittest.mock import patch

from fastapi import FastAPI
from pydantic import BaseModel

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.abspath(os.path.join(_HERE, "..", "..", ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cerebrum.memory.apis import MemoryQuery  # noqa: E402

from aios.memory.note import MemoryNote  # noqa: E402

USER = "dispatch_user"


class _QueryRequest(BaseModel):
    agent_name: str
    query_type: str
    query_data: MemoryQuery


def _build_app(executor) -> FastAPI:
    """The memory branch of ``runtime/launch.py``'s ``/query``."""
    app = FastAPI()

    @app.post("/query")
    async def handle_query(request: _QueryRequest):
        query = MemoryQuery(
            params=request.query_data.params,
            operation_type=request.query_data.operation_type,
        )
        return executor.execute_request(request.agent_name, query)

    return app


class MemoryQueryDispatchTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from aios.syscall.syscall import SyscallExecutor
        cls.executor = SyscallExecutor()
        cls.client = TestClient(_build_app(cls.executor))

    def setUp(self):
        self.executed = []
        self.notes = [
            MemoryNote(
                content='{"user_name": "Ada"}',
                metadata={"user_id": USER, "memory_type": "profile",
                          "owner_agent": "profile_agent",
                          "sharing_policy": "shared"},
            ),
            MemoryNote(
                content="User: hello\nAssistant: hi",
                metadata={"user_id": USER,
                          "memory_type": "conversation"},
            ),
        ]

        def fake_execute(agent_name, query):
            self.executed.append((agent_name, query.operation_type))
            return {"response": list(self.notes)}

        patcher = patch.object(
            self.executor, "_execute_syscall",
            side_effect=fake_execute,
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def _post(self, operation_type, params):
        return self.client.post("/query", json={
            "agent_name": "profile_agent",
            "query_type": "memory",
            "query_data": {"operation_type": operation_type,
                           "params": params},
        })

    def test_retrieve_memory_raw_returns_the_stored_notes(self):
        resp = self._post("retrieve_memory_raw", {
            "content": f"profile {USER}", "k": 5, "user_id": USER})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIsNotNone(body, "route answered with JSON null")
        self.assertEqual(
            self.executed, [("profile_agent", "retrieve_memory_raw")])
        notes = body["response"]
        self.assertEqual(
            [n["id"] for n in notes], [n.id for n in self.notes])
        self.assertEqual(notes[0]["content"], '{"user_name": "Ada"}')
        self.assertEqual(notes[0]["metadata"]["memory_type"], "profile")

    def test_unhandled_operation_is_an_error_not_null(self):
        # ``report_reward`` is a valid MemoryQuery operation_type that
        # /query does not serve (it has its own endpoint).
        with self.assertLogs("aios.syscall.syscall", "WARNING") as logs:
            resp = self._post("report_reward", {})
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertIsNotNone(body, "route answered with JSON null")
        self.assertIs(body["response"]["success"], False)
        self.assertIn("report_reward", body["response"]["error"])
        self.assertEqual(self.executed, [])
        self.assertIn("Unsupported memory operation_type",
                      "\n".join(logs.output))

    def test_executor_rejects_an_unknown_operation_directly(self):
        query = MemoryQuery.model_construct(
            operation_type="no_such_op", params={})
        result = self.executor.execute_request(
            "profile_agent", query)
        self.assertIsNotNone(result)
        self.assertIs(result["response"].success, False)
        self.assertIn("no_such_op", result["response"].error)
        self.assertEqual(self.executed, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

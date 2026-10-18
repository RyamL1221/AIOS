"""Tests for the memory formatter's profile / task-context templates
(Subtask 15, DEV_STATUS known issue 26): the agents store the SDK's
schema keys (user_name, current_project, ...), which must be rendered
with the readable templates, resolved through the SDK's KEY_ALIASES."""
import json
import unittest

from aios.memory.memory_formatter import format_memory

PROFILE = {"user_name": "Ana Ruiz", "preferred_tools": ["Jira", "Docker"],
           "preferred_language": "Go", "response_style": "concise"}
TASK = {"current_project": "Atlas", "active_experiment": "cache warmup",
        "goals": ["cut p99"], "blockers": ["no staging"],
        "next_steps": ["profile the loader"]}


class ProfileTemplateTest(unittest.TestCase):

    def test_schema_keys_get_readable_labels(self):
        out = format_memory(json.dumps(PROFILE), {"memory_type": "profile"})
        self.assertEqual(
            out, "User profile: Their name is Ana Ruiz. They prefer coding "
                 "in Go. They like using Jira, Docker. They prefer a concise "
                 "response style.")
        for raw in ("user_name", "preferred_tools", "preferred_language",
                    "response_style"):
            self.assertNotIn(raw, out)

    def test_short_keys_still_work_and_unknown_keys_pass_through(self):
        out = format_memory(json.dumps({"name": "Bo", "timezone": "UTC"}),
                            {"memory_type": "profile"})
        self.assertEqual(out, "User profile: Their name is Bo. "
                              "timezone: UTC.")

    def test_first_spelling_wins(self):
        out = format_memory(json.dumps({"user_name": "A", "name": "B"}),
                            {"memory_type": "profile"})
        self.assertEqual(out, "User profile: Their name is A.")


class TaskTemplateTest(unittest.TestCase):

    def test_schema_keys_get_readable_labels(self):
        out = format_memory(json.dumps(TASK),
                            {"memory_type": "task_context"})
        self.assertEqual(
            out, "Current task context: Working on project Atlas. Running "
                 "experiment: cache warmup. Goals: cut p99. Blockers: no "
                 "staging. Next steps: profile the loader.")


if __name__ == "__main__":
    unittest.main()

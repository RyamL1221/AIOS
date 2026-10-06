"""Tests for fact typing (Subtask 12): ``type_write`` on every fact type,
list-as-set comparison, one-sided keys, non-JSON text, and cases built
from real s11_tuned write texts.

Runnable standalone:
    .venv/bin/python tests/modules/memory/test_fact_types.py
"""
from __future__ import annotations

import json
import os
import sys
import unittest

_REPO_ROOT = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..")
)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from aios.memory.learner.fact_types import (  # noqa: E402
    key_alias_mismatch,
    type_write,
)

# Real s11_tuned write texts (user emily_chen_s11_tuned_s0).
PROFILE_T1 = (
    '{"user_name": "Emily Chen", "preferred_tools": ["Visual Studio Code", '
    '"Git", "Jira"], "preferred_language": "Python", '
    '"response_style": "casual"}'
)
# Trial 0 wrote the same profile under "name" instead of "user_name".
PROFILE_T0 = PROFILE_T1.replace('"user_name"', '"name"')
TASK_T0 = json.dumps({
    "current_project": "Weather Forecasting App",
    "active_experiment":
        "Integration of real-time weather data from multiple APIs",
    "goals": ["Ensure seamless data integration",
              "Optimize API response time", "Improve data accuracy"],
    "blockers": ["API rate limits", "Inconsistent data formats"],
    "next_steps": ["Refine data processing pipeline",
                   "Conduct performance testing"],
})


def _task(**changes):
    data = json.loads(TASK_T0)
    data.update(changes)
    return json.dumps(data)


class TypeWriteTest(unittest.TestCase):
    def test_new_when_no_nearest(self):
        self.assertEqual(type_write("profile", PROFILE_T1, None),
                         ("profile:new", []))
        self.assertEqual(type_write("task_context", TASK_T0, ""),
                         ("task_context:new", []))

    def test_new_when_nearest_is_not_an_object(self):
        self.assertEqual(
            type_write("profile", PROFILE_T1, "User: hi\nAssistant: hello"),
            ("profile:new", []))

    def test_real_duplicate_profile_is_unchanged(self):
        self.assertEqual(type_write("profile", PROFILE_T1, PROFILE_T1),
                         ("profile:unchanged", []))

    def test_unchanged_ignores_case_and_surrounding_space(self):
        nearest = PROFILE_T1.replace('"casual"', '"  Casual "')
        self.assertEqual(type_write("profile", PROFILE_T1, nearest),
                         ("profile:unchanged", []))

    def test_single_field(self):
        new = PROFILE_T1.replace('"Python"', '"Rust"')
        self.assertEqual(
            type_write("profile", new, PROFILE_T1),
            ("profile:preferred_language", ["preferred_language"]))

    def test_real_task_context_update_names_the_field(self):
        new = _task(blockers=["API rate limits"])
        self.assertEqual(type_write("task_context", new, TASK_T0),
                         ("task_context:blockers", ["blockers"]))

    def test_multi(self):
        new = _task(blockers=["API rate limits"],
                    active_experiment="Optimizing data caching strategies")
        self.assertEqual(
            type_write("task_context", new, TASK_T0),
            ("task_context:multi", ["active_experiment", "blockers"]))

    def test_lists_compare_as_sets(self):
        reordered = _task(
            blockers=["inconsistent data formats ", "API RATE LIMITS"],
            goals=list(reversed(json.loads(TASK_T0)["goals"])))
        self.assertEqual(type_write("task_context", reordered, TASK_T0),
                         ("task_context:unchanged", []))
        added = _task(blockers=["API rate limits",
                                "Inconsistent data formats", "No budget"])
        self.assertEqual(type_write("task_context", added, TASK_T0),
                         ("task_context:blockers", ["blockers"]))

    def test_key_on_one_side_only_counts_as_changed(self):
        with_extra = _task(deadline="Friday")
        self.assertEqual(type_write("task_context", with_extra, TASK_T0),
                         ("task_context:deadline", ["deadline"]))
        self.assertEqual(type_write("task_context", TASK_T0, with_extra),
                         ("task_context:deadline", ["deadline"]))

    def test_conversation_and_other_types_are_untyped(self):
        text = "User: what next?\nAssistant: ship it"
        self.assertEqual(type_write("conversation", text, text),
                         ("conversation", []))
        self.assertEqual(type_write("note", PROFILE_T1, PROFILE_T1),
                         ("note", []))
        self.assertEqual(type_write("", "x", None), ("unknown", []))
        self.assertEqual(type_write(None, "x", None), ("unknown", []))

    def test_non_json_text_of_a_structured_type(self):
        self.assertEqual(type_write("profile", "Emily likes Python", None),
                         ("profile", []))
        self.assertEqual(type_write("profile", '["a", "b"]', PROFILE_T1),
                         ("profile", []))

    def test_real_key_alias_is_not_merged_but_is_reported(self):
        # Same profile, "user_name" vs "name": NOT aliased, so both keys
        # count as changed.
        self.assertEqual(type_write("profile", PROFILE_T1, PROFILE_T0),
                         ("profile:multi", ["name", "user_name"]))
        self.assertEqual(key_alias_mismatch(PROFILE_T1, PROFILE_T0),
                         [("user_name", "name")])
        self.assertEqual(key_alias_mismatch(PROFILE_T0, PROFILE_T1),
                         [("user_name", "name")])
        self.assertEqual(key_alias_mismatch(PROFILE_T1, PROFILE_T1), [])
        self.assertEqual(key_alias_mismatch(PROFILE_T1, "not json"), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)

"""The suite runs Hypothesis with no deadline (tests/conftest.py; known
issue 35, AIOS DEV_STATUS)."""
from hypothesis import settings


def test_hypothesis_has_no_deadline():
    assert settings().deadline is None

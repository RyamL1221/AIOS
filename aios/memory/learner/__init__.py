"""Gate-learner sidecar package (Subtask 7).

Houses the persistent learned-state store for the future gate learner.
The store lives OUTSIDE Mem0 (its own SQLite file under ``.aios_state/``)
and survives kernel restarts. Nothing in this package is wired into any
request path yet — importing or constructing the store has no effect on
gate behavior.
"""
from __future__ import annotations

from .store import LearnerStore, LearnerStoreError, SchemaVersionError

__all__ = ["LearnerStore", "LearnerStoreError", "SchemaVersionError"]

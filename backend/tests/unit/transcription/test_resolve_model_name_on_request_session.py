"""The deployment's model name read on a request's own session (the live token's ``wm``).

Real Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``): a failed read aborts a
Postgres transaction, which only a real database shows.
"""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.services.system import system_setting_queries
from app.services.transcription.config import TranscriptionConfig

pytestmark = pytest.mark.unit


def test_a_failed_read_falls_back_and_leaves_the_request_session_usable(db_session, monkeypatch):
    """A database error while reading ``asr.local_model`` falls back to the environment's model
    and must not leave the request's transaction aborted: the live session's token commit follows
    on the same session."""

    def broken(db, _key):
        db.execute(text("SELECT * FROM no_such_table_for_this_test"))

    monkeypatch.setattr(system_setting_queries, "find_system_setting", broken)
    monkeypatch.setattr("app.core.config.settings.WHISPER_MODEL", "small")

    assert TranscriptionConfig._resolve_model_name(db_session) == "small"
    assert db_session.execute(text("SELECT 1")).scalar_one() == 1

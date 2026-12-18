"""B4 broad-except lane: outages must be visible, and only the documented errors are absorbed."""

from __future__ import annotations

import logging

import pytest
from opensearchpy.exceptions import ConnectionError as OSConnectionError
from sqlalchemy.exc import OperationalError


def _has_traceback(caplog, fragment: str) -> bool:
    return any(fragment in r.getMessage() and r.exc_info for r in caplog.records)


def test_collection_prompt_db_outage_is_not_no_prompt(monkeypatch, caplog):
    from app.tasks.transcription import downstream

    def broken():
        raise OperationalError("select", {}, Exception("db down"))

    monkeypatch.setattr("app.db.session_utils.session_scope", broken)
    with caplog.at_level(logging.ERROR), pytest.raises(OperationalError):
        downstream._get_collection_prompt_uuid(7)
    assert _has_traceback(caplog, "collection prompt")


def test_embedding_compat_opensearch_outage_logged_with_traceback(monkeypatch, caplog):
    from app.services.embeddings.embedding_mode_service import EmbeddingModeService
    from app.tasks.transcription import embeddings

    def down():
        raise OSConnectionError("N/A", "down", Exception("x"))

    monkeypatch.setattr(EmbeddingModeService, "get_embedding_dimension", staticmethod(down))
    with caplog.at_level(logging.ERROR):
        assert (
            embeddings._should_use_native_embeddings({"native_speaker_embeddings": {"a": [0.0]}})
            is False
        )
    assert _has_traceback(caplog, "Embedding dimension check failed")


def test_embedding_compat_programming_error_propagates(monkeypatch):
    from app.services.embeddings.embedding_mode_service import EmbeddingModeService
    from app.tasks.transcription import embeddings

    def bug():
        raise TypeError("bug")

    monkeypatch.setattr(EmbeddingModeService, "get_embedding_dimension", staticmethod(bug))
    with pytest.raises(TypeError):
        embeddings._should_use_native_embeddings({"native_speaker_embeddings": {"a": [0.0]}})

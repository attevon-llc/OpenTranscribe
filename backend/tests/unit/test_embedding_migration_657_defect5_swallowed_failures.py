"""``prepare_file`` separates a legitimate skip from a permanent failure (issue #657, defect 5).

``prepare_file`` used to return ``None`` for BOTH a legitimate skip (no speakers) and a real
permanent failure (missing storage_path, missing MinIO object), so a caller counted a
permanently-missing file as done. ``PermanentFileError`` now separates the two cases; the
speaker-attribute migration routes it to its failed-files list.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from app.tasks.embeddings import migration_pipeline as pipeline_mod


def _make_query_db(monkeypatch, speakers, segments):
    """A stand-in session, with the two repository reads ``prepare_file`` makes answering
    ``speakers`` and ``segments`` (in time order) for the file."""
    monkeypatch.setattr(
        "app.services.embeddings.migration_task_queries.speakers_of_file",
        lambda db, file_id: speakers,
    )
    monkeypatch.setattr(
        "app.services.transcripts.segment_task_queries.file_segments_in_order",
        lambda db, file_id: segments,
    )
    return MagicMock()


@pytest.mark.unit
class TestPrepareFileDistinguishesSkipFromFailure:
    def test_missing_storage_path_raises_permanent_file_error(self, monkeypatch):
        media_file = MagicMock(storage_path=None, id=1, user_id=1)
        speaker = MagicMock(id=10, uuid="spk-uuid", name="Speaker 1", profile_id=None)
        segment = MagicMock(speaker_id=10, start_time=0.0, end_time=1.0)

        db = _make_query_db(monkeypatch, speakers=[speaker], segments=[segment])

        monkeypatch.setattr(pipeline_mod, "session_scope", lambda: _FakeSessionCtx(db))
        monkeypatch.setattr(
            "app.services.access.uuid_helpers.get_file_by_uuid", lambda db_arg, uuid: media_file
        )

        with pytest.raises(pipeline_mod.PermanentFileError):
            pipeline_mod.prepare_file("file-uuid-1")

    def test_missing_minio_object_raises_permanent_file_error(self, monkeypatch):
        media_file = MagicMock(storage_path="path/to/object", id=1, user_id=1)
        speaker = MagicMock(id=10, uuid="spk-uuid", name="Speaker 1", profile_id=None)
        segment = MagicMock(speaker_id=10, start_time=0.0, end_time=1.0)

        db = _make_query_db(monkeypatch, speakers=[speaker], segments=[segment])

        monkeypatch.setattr(pipeline_mod, "session_scope", lambda: _FakeSessionCtx(db))
        monkeypatch.setattr(
            "app.services.access.uuid_helpers.get_file_by_uuid", lambda db_arg, uuid: media_file
        )

        fake_minio = MagicMock()
        fake_minio.stat_object.side_effect = Exception("NoSuchKey")
        monkeypatch.setattr("app.services.storage.minio_service.minio_client", fake_minio)

        with pytest.raises(pipeline_mod.PermanentFileError):
            pipeline_mod.prepare_file("file-uuid-1")

    def test_no_speakers_is_a_legitimate_skip_returns_none(self, monkeypatch):
        media_file = MagicMock(storage_path="path/to/object", id=1, user_id=1)
        db = _make_query_db(monkeypatch, speakers=[], segments=[])

        monkeypatch.setattr(pipeline_mod, "session_scope", lambda: _FakeSessionCtx(db))
        monkeypatch.setattr(
            "app.services.access.uuid_helpers.get_file_by_uuid", lambda db_arg, uuid: media_file
        )

        assert pipeline_mod.prepare_file("file-uuid-1") is None


class _FakeSessionCtx:
    def __init__(self, db):
        self._db = db

    def __enter__(self):
        return self._db

    def __exit__(self, *exc):
        return False

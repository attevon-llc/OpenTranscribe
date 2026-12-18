"""``rediarize_task`` helpers: an outage degrades loudly, a bug is not mistaken for one."""

import logging
from unittest.mock import MagicMock

import pytest
from sqlalchemy.exc import OperationalError

from app.tasks.diarization import rediarize_task


def _traceback_logged(caplog, fragment: str) -> bool:
    return any(fragment in r.getMessage() and r.exc_info for r in caplog.records)


def _lookup_raising(exc: Exception):
    def _lookup(db, file_id):
        raise exc

    return _lookup


def test_asr_provider_lookup_outage_falls_back_with_a_traceback(monkeypatch, caplog):
    down = OperationalError("select", {}, Exception("db down"))
    monkeypatch.setattr(rediarize_task, "recorded_asr_provider", _lookup_raising(down))
    with caplog.at_level(logging.WARNING, logger=rediarize_task.logger.name):
        assert rediarize_task._resolve_asr_provider(MagicMock(), 5) == "local"
    assert _traceback_logged(caplog, "Could not resolve asr_provider")


def test_asr_provider_lookup_bug_propagates(monkeypatch):
    monkeypatch.setattr(
        rediarize_task, "recorded_asr_provider", _lookup_raising(AttributeError("bug"))
    )
    with pytest.raises(AttributeError):
        rediarize_task._resolve_asr_provider(MagicMock(), 5)


class _ReachedOriginalFallbackError(Exception):
    pass


def test_temp_wav_fetch_outage_falls_back_to_the_engine_decode_with_a_traceback(
    monkeypatch, caplog
):
    from app.utils import scratch_volume

    monkeypatch.setattr(scratch_volume, "is_scratch_available", lambda: False)
    monkeypatch.setattr(rediarize_task, "temp_audio_available", lambda *a, **k: True)

    def _down(file_uuid, path):
        raise OSError("minio unreachable")

    def _original(url, path, **_kwargs):
        raise _ReachedOriginalFallbackError

    import app.services.storage.presigned as presigned_minio_service
    from app.tasks.transcription import audio_processor

    monkeypatch.setattr(rediarize_task, "download_temp_audio", _down)
    monkeypatch.setattr(
        presigned_minio_service, "get_internal_presigned_url", lambda *_a, **_k: "url"
    )
    monkeypatch.setattr(audio_processor, "write_wav", _original)
    with caplog.at_level(logging.WARNING, logger=rediarize_task.logger.name):
        with pytest.raises(_ReachedOriginalFallbackError):
            rediarize_task._prepare_audio("a/b.mp4", file_uuid="u-1")
    assert _traceback_logged(caplog, "temp WAV fetch failed")


def test_downstream_dispatch_failure_is_traced_and_the_next_stage_still_runs(monkeypatch, caplog):
    from app.services.transcription import stage_dispatch

    calls: list[str] = []

    def _dispatch(stage, file_uuid, file_id=None, user_id=None):
        calls.append(stage)
        if stage == "summarize":
            raise ValueError("unknown stage")

    monkeypatch.setattr(stage_dispatch, "dispatch_task_by_name", _dispatch)
    with caplog.at_level(logging.ERROR, logger=rediarize_task.logger.name):
        rediarize_task._dispatch_downstream(["summarize", "topics"], "u-1", file_id=1, user_id=2)

    assert calls == ["summarize", "topics"]
    assert _traceback_logged(caplog, "Failed to dispatch downstream task 'summarize'")

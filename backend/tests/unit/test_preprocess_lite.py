"""Preprocess-lite: when the engine decodes the file, preprocess does not.

An engine that advertises ``source.media`` reads the original by object key, so the ffmpeg WAV,
its MinIO and shared-volume staging and the waveform task are skipped; metadata extraction and
the playback rendition stay. An engine without it (no decoder child yet) gets the 16 kHz WAV on
the shared volume, still without the waveform task (the engine returns the peaks). A run the
Python path serves is unchanged (the last part of this file).
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import pytest

from app.tasks.transcription import preprocess
from app.tasks.transcription.engine_routing import EngineRoute
from tests.unit._plan_contexts import plan_context

pytestmark = pytest.mark.unit

ROUTE = EngineRoute(family="whisper").to_context()


class _Calls:
    def __init__(self) -> None:
        self.names: list[str] = []

    def hit(self, name: str):
        def _fn(*_a, **_k):
            self.names.append(name)
            return f"<{name}>"

        return _fn


@pytest.fixture
def stubs(monkeypatch):
    calls = _Calls()
    media = SimpleNamespace(
        id=1,
        user_id=2,
        storage_path="user_2/file.mp4",
        filename="file.mp4",
        content_type="video/mp4",
        audio_stream_index=None,
    )
    monkeypatch.setattr(preprocess, "session_scope", lambda: contextlib.nullcontext(object()))
    monkeypatch.setattr("app.services.uuid_helpers.get_file_by_uuid", lambda db, u: media)
    monkeypatch.setattr(preprocess, "update_task_status", lambda *_a, **_k: None)
    monkeypatch.setattr(preprocess, "send_progress_notification", lambda *_a, **_k: None)
    monkeypatch.setattr(
        preprocess, "_dispatch_playback_rendition_if_needed", calls.hit("rendition")
    )
    monkeypatch.setattr(preprocess, "_dispatch_waveform_if_missing", calls.hit("waveform"))
    monkeypatch.setattr(preprocess, "stage_engine_shared_volume_wav", calls.hit("shared_wav"))
    monkeypatch.setattr("app.services.minio_service.upload_temp_audio", calls.hit("upload_temp"))
    monkeypatch.setattr(preprocess, "extract_audio_from_video", calls.hit("ffmpeg_video"))
    monkeypatch.setattr(preprocess, "prepare_audio_for_transcription", calls.hit("ffmpeg_audio"))
    monkeypatch.setattr(preprocess, "_extract_metadata_best_effort", calls.hit("metadata"))
    monkeypatch.setattr(
        "app.services.minio_service.get_internal_presigned_url", lambda *_a, **_k: "http://minio/x"
    )
    monkeypatch.setattr(
        "app.services.minio_service.download_file_to_path",
        lambda _key, path: open(path, "wb").close(),
    )
    monkeypatch.setattr(preprocess.os.path, "getsize", lambda _p: 4096)
    monkeypatch.setattr(
        preprocess.shutil, "copy2", lambda *_a, **_k: calls.names.append("copy_wav")
    )
    return calls, media


def _run(route, plan="local_gpu"):
    return preprocess._run_preprocess(
        "file-uuid",
        "task-1",
        plan_context(plan),
        None,
        None,
        None,
        None,
        None,
        None,
        None,
        route,
    )


@pytest.mark.parametrize("content_type", ["video/mp4", "audio/mpeg"])
def test_an_engine_run_extracts_no_audio_stages_no_wav_and_dispatches_no_waveform(
    stubs, content_type, monkeypatch
):
    calls, media = stubs
    monkeypatch.setattr(preprocess, "engine_decodes_media", lambda: True)
    media.content_type = content_type
    media.filename = "file.mp4" if content_type.startswith("video") else "file.mp3"
    context = _run(ROUTE)
    forbidden = {
        "ffmpeg_video",
        "ffmpeg_audio",
        "upload_temp",
        "shared_wav",
        "waveform",
        "copy_wav",
    }
    assert forbidden.isdisjoint(calls.names), calls.names
    assert {"metadata", "rendition"} <= set(calls.names)
    assert context["audio_temp_path"] == "" and context["local_wav_path"] == ""
    assert context["engine_route"] == ROUTE


@pytest.mark.parametrize("content_type", ["video/mp4", "audio/mpeg"])
def test_a_python_run_still_extracts_stages_and_dispatches_the_waveform(stubs, content_type):
    calls, media = stubs
    media.content_type = content_type
    media.filename = "file.mp4" if content_type.startswith("video") else "file.mp3"
    context = _run(None)
    assert {"upload_temp", "shared_wav", "waveform", "metadata", "rendition"} <= set(calls.names)
    assert {"ffmpeg_video", "ffmpeg_audio"} & set(calls.names)
    assert context["audio_temp_path"] == "<upload_temp>"
    assert context["engine_route"] is None


@pytest.mark.parametrize("content_type", ["video/mp4", "audio/mpeg"])
def test_an_engine_that_cannot_decode_gets_the_staged_wav_and_no_waveform_task(
    stubs, content_type, monkeypatch
):
    calls, media = stubs
    monkeypatch.setattr(preprocess, "engine_decodes_media", lambda: False)
    media.content_type = content_type
    media.filename = "file.mp4" if content_type.startswith("video") else "file.mp3"
    context = _run(ROUTE)
    assert {"shared_wav", "metadata", "rendition"} <= set(calls.names), calls.names
    assert {"ffmpeg_video", "ffmpeg_audio"} & set(calls.names)
    assert "waveform" not in calls.names
    assert context["local_wav_path"] == "<shared_wav>"
    assert context["engine_route"] == ROUTE

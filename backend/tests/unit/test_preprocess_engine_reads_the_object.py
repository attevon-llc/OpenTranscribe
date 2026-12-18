"""Preprocess never downloads the original: the engine reads it by presigned URL.

U-6: the metadata pass and, for a pipeline the engine does not decode itself, the 16 kHz WAV both
go to the engine (``Media.Probe`` and ``Media.Render``) against one presigned URL, for audio and
video alike, so nothing here fetches the whole object.
"""

from __future__ import annotations

import pytest

import app.services.storage.objects as objects_minio_service
import app.services.storage.presigned as presigned_minio_service
from app.tasks.transcription import preprocess

URL = "http://minio:9000/media/user_7/a.flac?X-Amz-Signature=x"


@pytest.fixture
def seams(monkeypatch):
    calls: dict[str, list] = {"download": [], "metadata": [], "wav": []}

    monkeypatch.setattr(
        objects_minio_service, "download_file", lambda name, *a, **k: calls["download"].append(name)
    )
    monkeypatch.setattr(
        presigned_minio_service, "get_internal_presigned_url", lambda name, expires: URL
    )
    monkeypatch.setattr(preprocess, "send_progress_notification", lambda *a, **k: None)
    monkeypatch.setattr(
        preprocess,
        "_extract_metadata_best_effort",
        lambda *args, **kwargs: calls["metadata"].append(args),
    )
    monkeypatch.setattr(
        preprocess,
        "write_wav",
        lambda url, path, **kwargs: calls["wav"].append((url, path, kwargs)),
    )
    return calls


def _run(tmp_path, *, is_video, extract_audio, track=None):
    preprocess._preprocess_media(
        "user_7/a.flac",
        str(tmp_path / "audio.wav"),
        9,
        7,
        "video/mp4" if is_video else "audio/flac",
        "task-1",
        track,
        is_video=is_video,
        extract_audio=extract_audio,
    )


@pytest.mark.parametrize("is_video", [False, True])
def test_an_engine_that_decodes_the_original_gets_metadata_only(seams, tmp_path, is_video):
    _run(tmp_path, is_video=is_video, extract_audio=False)

    assert seams["download"] == [], "the engine reads the object itself"
    assert seams["wav"] == []
    assert seams["metadata"] == [(9, "video/mp4" if is_video else "audio/flac", URL, "task-1")]


@pytest.mark.parametrize("is_video", [False, True])
def test_a_pipeline_that_needs_the_wav_has_the_engine_write_it_from_the_same_url(
    seams, tmp_path, is_video
):
    _run(tmp_path, is_video=is_video, extract_audio=True, track=2)

    assert seams["download"] == []
    assert seams["wav"] == [(URL, str(tmp_path / "audio.wav"), {"audio_stream_index": 2})]
    assert len(seams["metadata"]) == 1
    assert seams["metadata"][0][2] == URL


def test_a_wav_failure_is_pipeline_fatal_and_a_metadata_failure_is_not(
    seams, tmp_path, monkeypatch
):
    def refuse(url, path, **kwargs):
        raise ValueError("This file is empty and contains no content to process.")

    monkeypatch.setattr(preprocess, "write_wav", refuse)

    with pytest.raises(ValueError, match="empty"):
        _run(tmp_path, is_video=True, extract_audio=True)

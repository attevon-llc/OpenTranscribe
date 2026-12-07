"""U-6, first half: an engine that decodes the original reads it from object storage itself, so
preprocess never downloads the whole object for it, whether the upload is audio or video.

The metadata pass gets the presigned URL (ranged reads), as the video path already did.
"""

from __future__ import annotations

import pytest

from app.services import minio_service
from app.tasks.transcription import preprocess

URL = "http://minio:9000/media/user_7/a.flac?X-Amz-Signature=x"


@pytest.fixture
def seams(monkeypatch):
    calls: dict[str, list] = {"download": [], "metadata": []}

    def _download(name, path):
        calls["download"].append(name)

    monkeypatch.setattr(minio_service, "download_file_to_path", _download)
    monkeypatch.setattr(minio_service, "get_internal_presigned_url", lambda name, expires: URL)
    monkeypatch.setattr(preprocess, "send_progress_notification", lambda *a, **k: None)
    monkeypatch.setattr(
        preprocess,
        "_extract_metadata_best_effort",
        lambda *a, **k: calls["metadata"].append(k),
    )
    return calls


@pytest.mark.parametrize("prepare", ["_preprocess_audio", "_preprocess_video"])
def test_the_engine_path_downloads_nothing(seams, tmp_path, prepare):
    source = getattr(preprocess, prepare)(
        "user_7/a.flac",
        ".flac",
        str(tmp_path),
        str(tmp_path / "audio.wav"),
        9,
        7,
        "audio/flac",
        "task-1",
        None,
        extract_audio=False,
    )

    assert seams["download"] == [], "the engine reads the object itself"
    assert source == URL
    assert len(seams["metadata"]) == 1
    assert seams["metadata"][0].get("presigned_url") == URL
    assert seams["metadata"][0].get("existing_local_path") is None

"""A yt-dlp download is uploaded from the open file, never read whole into memory (U-7).

``_download_and_stage_media`` used ``io.BytesIO(source.read())``: a 15 GB download became a
15 GB allocation in a Celery worker. MinIO's ``put_object`` takes any file-like with a known
length, so the open file is passed straight through, as the watch import already does.
"""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import pytest

from app.services import media_download_staging as staging
from app.services.media_download_service import MediaDownloadService
from app.services.protected_media_types import DownloadedMedia
from app.services.protected_media_types import MediaRequest

PAYLOAD = b"0123456789" * 1000


@pytest.fixture
def staged_upload(monkeypatch, tmp_path):
    """A staging run whose download is a real file and whose upload records what it got."""
    monkeypatch.setattr(staging.settings, "TEMP_DIR", tmp_path)
    service = MediaDownloadService()
    seen: dict[str, Any] = {}

    def _download(request, directory, progress_callback=None, quality=None):
        path = Path(directory) / "clip.mp4"
        path.write_bytes(PAYLOAD)
        return DownloadedMedia(file_path=str(path), filename="clip.mp4", info={})

    def _upload(*, file_content, file_size, object_name, content_type):
        seen["type"] = type(file_content)
        seen["bytes"] = file_content.read()
        seen["size"] = file_size

    for name, value in {
        "extract_video_info": lambda request: {"id": "v1"},
        "download_video": _download,
        "_extract_technical_metadata": lambda path: {},
        "_prepare_media_metadata": lambda url, info: {},
    }.items():
        monkeypatch.setattr(service, name, value)
    monkeypatch.setattr(staging, "_imohash_of", lambda *a: None)
    monkeypatch.setattr(staging, "_get_thumbnail_with_fallback", lambda *a, **k: None)
    monkeypatch.setattr(staging, "upload_file_tuned", _upload)
    service._download_and_stage_media(MediaRequest("https://m.example.com/v", user_id=7), file_id=1)
    return seen


def test_the_upload_receives_the_open_file_and_not_a_copy_in_memory(staged_upload):
    assert staged_upload["bytes"] == PAYLOAD
    assert staged_upload["size"] == len(PAYLOAD)
    assert not issubclass(staged_upload["type"], io.BytesIO), "the whole file was copied to memory"
    assert issubclass(staged_upload["type"], io.BufferedReader)

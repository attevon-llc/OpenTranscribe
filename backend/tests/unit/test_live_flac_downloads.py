"""A live recording is ``live/<uuid>/audio.flac`` titled by its session, not by a file name.

Its ``filename`` is the title (no extension, or a dotted one such as ``Standup 10.30``), so the
bytes' format has to come from the stored object, and a download must be named for what it is.
"""

from __future__ import annotations

from typing import Any

import pytest

from app.api.endpoints.files import media_delivery
from app.models.media import MediaFile
from app.utils.download_names import download_base_name
from app.utils.download_names import stored_extension

pytestmark = pytest.mark.unit

FLAC_KEY = "live/6f1c2e3a-0000-4000-8000-000000000001/audio.flac"
WAV_KEY = "live/6f1c2e3a-0000-4000-8000-000000000001/audio.wav"


def _recording(**overrides: Any) -> MediaFile:
    media_file = MediaFile(
        id=7,
        filename="Standup 10.30",
        storage_path=FLAC_KEY,
        content_type="audio/flac",
        status="completed",
        live=True,
    )
    for key, value in overrides.items():
        setattr(media_file, key, value)
    return media_file


@pytest.mark.parametrize(
    ("storage_path", "content_type", "expected"),
    [
        (FLAC_KEY, "audio/flac", ".flac"),
        (WAV_KEY, "audio/wav", ".wav"),
        ("media/7/a.MP3", "audio/mpeg", ".mp3"),
        ("", "audio/flac", ".flac"),
        (None, "audio/x-flac", ".flac"),
        ("media/7/noext", "audio/mpeg", ""),
        ("media/7/noext", "application/octet-stream", ""),
        ("", None, ""),
    ],
)
def test_the_stored_extension_names_the_bytes(storage_path, content_type, expected):
    assert stored_extension(storage_path, content_type) == expected


def test_a_live_title_is_the_whole_base_name():
    assert download_base_name("Standup 10.30", live=True) == "Standup 10.30"
    assert download_base_name("Standup", live=True) == "Standup"


def test_an_uploaded_name_loses_only_its_extension():
    assert download_base_name("talk.final.mp3", live=False) == "talk.final"
    assert download_base_name("noext", live=False) == "noext"


@pytest.mark.parametrize(
    ("mode", "expected"),
    [("audio_original", True), ("audio_wav", False), ("audio_mp3", False)],
)
def test_flac_bytes_pass_through_only_as_the_original(mode, expected):
    assert media_delivery._audio_passthrough(_recording(), mode) is expected


def test_a_title_that_looks_like_wav_does_not_pass_flac_through_as_wav():
    titled = _recording(filename="Interview.wav")
    assert media_delivery._audio_passthrough(titled, "audio_wav") is False


def test_a_recording_written_as_wav_passes_through_as_wav():
    legacy = _recording(storage_path=WAV_KEY, content_type="audio/wav")
    assert media_delivery._audio_passthrough(legacy, "audio_wav") is True
    assert media_delivery._audio_passthrough(legacy, "audio_mp3") is False


def test_the_original_download_is_named_for_its_format(monkeypatch):
    import app.services.storage.presigned as presigned_minio_service

    seen: dict[str, Any] = {}

    def _presign(path, download_filename, content_type):
        seen.update(path=path, name=download_filename, content_type=content_type)
        return "https://store/x"

    monkeypatch.setattr(presigned_minio_service, "get_presigned_download_url", _presign)

    ready = media_delivery._resolve_ready_download(_recording(), "audio_original")

    assert ready == {"url": "https://store/x", "filename": "Standup 10.30.flac"}
    assert seen == {
        "path": FLAC_KEY,
        "name": "Standup 10.30.flac",
        "content_type": "audio/flac",
    }


def test_an_uploaded_original_keeps_its_own_name(monkeypatch):
    import app.services.storage.presigned as presigned_minio_service

    monkeypatch.setattr(
        presigned_minio_service,
        "get_presigned_download_url",
        lambda path, download_filename, content_type: "u",
    )
    upload = MediaFile(
        id=8,
        filename="talk.m4a",
        storage_path="media/7/abc.m4a",
        content_type="audio/mp4",
        status="completed",
        live=False,
    )

    ready = media_delivery._resolve_ready_download(upload, "audio_original")

    assert ready is not None
    assert ready["filename"] == "talk.m4a"


def test_a_flac_recording_plays_directly_as_audio_flac():
    from app.services.playback.decision import MediaProbe
    from app.services.playback.decision import build_profile
    from app.services.playback.delivery import original_content_type

    profile = build_profile(
        MediaProbe(formats=frozenset({"flac"}), audio_codec="flac", video_codec=None)
    )

    assert profile["route"] == "direct"
    assert profile["mime"] == "audio/flac"
    assert original_content_type(_recording()) == "audio/flac"

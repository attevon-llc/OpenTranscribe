"""``VideoProcessingService`` composed of its subtitle-embed and audio-extraction mixins.

The service was split by concern (``video_subtitle_burn`` / ``audio_extraction``); these tests run
the pieces that no other test drove end to end, against the fake engine ``Media`` service
(``fixtures/fake_media_engine.py``, so the real request building and reply mapping are in the
path) and a recording stand-in for object storage, so a method that fell out of the composition
(or a helper that lost its caller's module) fails here rather than at the first user download.
That the real child writes these files is proven by the engine's own tests
(``ot-engine-audio/tests/ffmpeg_export.rs``).
"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from typing import cast

import pytest

from app.core.exceptions import StorageError
from app.core.redaction_config import EffectiveRedactionConfig
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import engine_error_for
from app.services.captions.video_subtitle_burn import VideoSubtitleBurnMixin
from app.services.media import audio_extraction
from app.services.media.audio_extraction import AudioExtractionMixin
from app.services.media.audio_extraction import NoAudioTrackError
from app.services.media.video_processing_service import VideoProcessingService
from app.services.storage.minio_bucket_admin import MinIOService


class _Storage:
    """Records uploads; ``stat_object`` raises on a miss."""

    def __init__(self, cached: dict[str, str] | None = None) -> None:
        self.cached = cached or {}
        self.uploads: list[dict[str, Any]] = []

    def upload_file(
        self, *, file_path: str, bucket_name: str, object_name: str, content_type: str
    ) -> None:
        self.uploads.append(
            {
                "key": object_name,
                "bucket": bucket_name,
                "content_type": content_type,
                "size": Path(file_path).stat().st_size,
                "suffix": Path(file_path).suffix,
            }
        )
        self.cached[object_name] = content_type

    def stat_object(self, bucket: str, key: str) -> SimpleNamespace:
        if key not in self.cached:
            raise StorageError("Storage error while reading object stats: NoSuchKey")
        return SimpleNamespace(content_type=self.cached[key])


def _service(storage: _Storage) -> VideoProcessingService:
    svc = VideoProcessingService.__new__(VideoProcessingService)
    svc.minio_service = cast(MinIOService, storage)
    svc.cache_bucket = "cache-bucket"
    return svc


@pytest.fixture(autouse=True)
def _presigned_original(monkeypatch):
    for module in (
        "app.services.media.audio_extraction",
        "app.services.captions.video_subtitle_burn",
    ):
        monkeypatch.setattr(
            f"{module}.get_internal_presigned_url",
            lambda key, expires=3600, bucket_name=None: f"https://objects.example/{key}?sig",
        )


def test_service_is_composed_of_both_mixins():
    assert issubclass(VideoProcessingService, VideoSubtitleBurnMixin)
    assert issubclass(VideoProcessingService, AudioExtractionMixin)
    for name in ("extract_audio", "peek_cached_audio", "embed_subtitles_in_video"):
        assert callable(getattr(VideoProcessingService, name))


def test_extract_audio_mp3_uploads_what_the_engine_wrote_then_hits_the_cache(
    fake_media_engine, monkeypatch
):
    fake_media_engine.export_extension, fake_media_engine.export_content_type = (
        "mp3",
        "audio/mpeg",
    )
    storage = _Storage()
    svc = _service(storage)
    monkeypatch.setattr(
        VideoProcessingService, "_media_filename", staticmethod(lambda file_id: "talk.mkv")
    )
    monkeypatch.setattr(
        VideoProcessingService, "_media_audio_stream_index", staticmethod(lambda file_id: 1)
    )

    key, ext, content_type = svc.extract_audio(5, "media/talk.mkv", "mp3")

    assert (key, ext, content_type) == ("derived/5_talk_audio_mp3.mp3", "mp3", "audio/mpeg")
    (request,) = fake_media_engine.requests
    assert request.kind == pb.RENDER_KIND_AUDIO_EXPORT
    assert request.audio_format == pb.AUDIO_EXPORT_FORMAT_MP3
    assert request.audio_stream_index == 1
    assert request.source.presigned_url == "https://objects.example/media/talk.mkv?sig"
    assert len(storage.uploads) == 1
    assert storage.uploads[0]["key"] == key
    assert storage.uploads[0]["size"] == len(fake_media_engine.rendition)
    assert storage.uploads[0]["content_type"] == "audio/mpeg"

    # Second call is served from the cache: no new upload, no new engine call.
    assert svc.extract_audio(5, "media/talk.mkv", "mp3") == (key, ext, content_type)
    assert len(storage.uploads) == 1 and len(fake_media_engine.requests) == 1


def test_extract_audio_original_keeps_the_extension_the_engine_chose(
    fake_media_engine, monkeypatch
):
    storage = _Storage()
    svc = _service(storage)
    monkeypatch.setattr(
        VideoProcessingService, "_media_filename", staticmethod(lambda file_id: "talk.mkv")
    )
    monkeypatch.setattr(
        VideoProcessingService, "_media_audio_stream_index", staticmethod(lambda file_id: None)
    )

    key, ext, content_type = svc.extract_audio(5, "media/talk.mkv", "original")

    assert (key, ext, content_type) == ("derived/5_talk_audio_original", "m4a", "audio/mp4")
    assert fake_media_engine.requests[0].audio_format == pb.AUDIO_EXPORT_FORMAT_ORIGINAL
    assert not fake_media_engine.requests[0].HasField("audio_stream_index")
    # A cached "original" recovers its extension from the stored content type.
    assert svc.peek_cached_audio(5, "talk.mkv", "original") == (key, "m4a", "audio/mp4")


def test_extract_audio_without_an_audio_stream_raises_no_audio_track(
    fake_media_engine, monkeypatch
):
    storage = _Storage()
    svc = _service(storage)
    monkeypatch.setattr(
        VideoProcessingService, "_media_filename", staticmethod(lambda file_id: "silent.mkv")
    )
    monkeypatch.setattr(
        VideoProcessingService, "_media_audio_stream_index", staticmethod(lambda file_id: None)
    )
    fake_media_engine.failure = engine_error_for("INVALID_ARGUMENT", "NO_AUDIO_TRACK")

    with pytest.raises(NoAudioTrackError):
        svc.extract_audio(5, "media/silent.mkv", "original")
    assert storage.uploads == []


def test_extract_audio_lets_every_other_engine_failure_through(fake_media_engine, monkeypatch):
    svc = _service(_Storage())
    monkeypatch.setattr(
        VideoProcessingService, "_media_filename", staticmethod(lambda file_id: "talk.mkv")
    )
    monkeypatch.setattr(
        VideoProcessingService, "_media_audio_stream_index", staticmethod(lambda file_id: None)
    )
    fake_media_engine.failure = engine_error_for("INVALID_ARGUMENT", "MEDIA_UNREADABLE")

    with pytest.raises(type(fake_media_engine.failure)) as caught:
        svc.extract_audio(5, "media/talk.mkv", "mp3")
    assert not isinstance(caught.value, NoAudioTrackError)


def test_peek_cached_audio_reports_a_miss_and_a_preset_hit():
    svc = _service(_Storage(cached={"derived/7_talk_audio_wav.wav": "audio/wav"}))

    assert svc.peek_cached_audio(7, "talk.mkv", "mp3") is None
    assert svc.peek_cached_audio(7, "talk.mkv", "WAV") == (
        "derived/7_talk_audio_wav.wav",
        "wav",
        "audio/wav",
    )
    assert audio_extraction.NoAudioTrackError is NoAudioTrackError


def test_embed_subtitles_sends_the_masked_srt_and_uploads_the_engines_file(
    fake_media_engine, monkeypatch
):
    storage = _Storage()
    svc = _service(storage)
    monkeypatch.setattr(
        VideoProcessingService,
        "_generate_subtitles",
        lambda self, file_id, include_speakers, cfg: b"1\n00:00:00,000 --> 00:00:00,900\nhello\n",
    )

    key = svc.embed_subtitles_in_video(
        9,
        "media/talk.mkv",
        output_format="mkv",
        original_filename="talk.mkv",
        redaction_cfg=EffectiveRedactionConfig(enabled=False),
        masked_audio=None,
        audio_reader_id=1,
    )

    assert key == "derived/9_talk_with_speakers.mp4"
    (request,) = fake_media_engine.requests
    assert request.kind == pb.RENDER_KIND_SUBTITLE_MUX
    assert request.subtitle_container == pb.SUBTITLE_CONTAINER_MKV
    assert request.subtitles == b"1\n00:00:00,000 --> 00:00:00,900\nhello\n"
    assert request.source.presigned_url == "https://objects.example/media/talk.mkv?sig"
    assert [(u["key"], u["bucket"], u["content_type"]) for u in storage.uploads] == [
        (key, "cache-bucket", "video/mkv")
    ]
    assert storage.uploads[0]["size"] == len(fake_media_engine.rendition)

    # Already cached: returns the key without a second render.
    assert (
        svc.embed_subtitles_in_video(
            9,
            "media/talk.mkv",
            output_format="mkv",
            original_filename="talk.mkv",
            redaction_cfg=EffectiveRedactionConfig(enabled=False),
            masked_audio=None,
            audio_reader_id=1,
        )
        == key
    )
    assert len(storage.uploads) == 1 and len(fake_media_engine.requests) == 1


def test_an_unknown_output_format_is_muxed_as_mp4(fake_media_engine, monkeypatch):
    svc = _service(_Storage())
    monkeypatch.setattr(VideoProcessingService, "_generate_subtitles", lambda self, *a: b"1\n")

    svc.embed_subtitles_in_video(
        9,
        "media/talk.avi",
        output_format="avi",
        original_filename="talk.avi",
        redaction_cfg=EffectiveRedactionConfig(enabled=False),
        masked_audio=None,
        audio_reader_id=1,
    )

    assert fake_media_engine.requests[0].subtitle_container == pb.SUBTITLE_CONTAINER_MP4

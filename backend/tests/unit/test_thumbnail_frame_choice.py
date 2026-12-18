"""Thumbnail frame choice: the seek point, and what is asked of the engine's MediaService.Thumbnail.

The filter chain itself (sample, drop black frames, most representative frame, scale down, WebP)
runs in the engine's sandboxed ffmpeg child; its behaviour on a black slate, on a small video and
on audio is proven against the pinned ffmpeg by ``engine/crates/ot-engine-audio/tests/
ffmpeg_thumbnail.rs``.
"""

import pytest

import app.core.constants.media as media_constants
from app.engine_client import errors
from app.services.media import thumbnail as thumb
from tests.fixtures.fake_media_engine import FAKE_WEBP


@pytest.mark.parametrize(
    ("duration", "expected"),
    [
        (None, 1.0),
        (0, 1.0),
        (-5, 1.0),
        (0.8, 0.4),  # never past the end
        (1.5, 0.75),
        (10, 1.0),
        (100, 5.0),
        (3600, media_constants.THUMBNAIL_MAX_SEEK_SECONDS),
    ],
)
def test_seek_is_clamped(duration, expected):
    assert thumb.thumbnail_seek_seconds(duration) == pytest.approx(expected)


def test_the_engine_gets_the_url_the_computed_seek_and_the_settings(fake_media_engine):
    out = thumb.generate_thumbnail_from_url("http://minio:9000/v.mp4?sig", duration=200)

    assert out == FAKE_WEBP
    assert len(fake_media_engine.requests) == 1
    request = fake_media_engine.requests[0]
    assert request.source.presigned_url == "http://minio:9000/v.mp4?sig"
    assert request.seek_s == pytest.approx(10.0)
    assert (request.sample_fps, request.candidate_frames, request.black_percent) == (
        media_constants.THUMBNAIL_SAMPLE_FPS,
        media_constants.THUMBNAIL_CANDIDATE_FRAMES,
        media_constants.THUMBNAIL_BLACK_PERCENT,
    )
    assert (request.max_dimension, request.quality) == (
        media_constants.THUMBNAIL_MAX_DIMENSION,
        media_constants.THUMBNAIL_QUALITY_WEBP,
    )


def test_unknown_duration_seeks_the_default(fake_media_engine):
    thumb.generate_thumbnail_from_url("http://minio:9000/v.mp4")
    assert fake_media_engine.requests[0].seek_s == pytest.approx(1.0)


def test_media_without_a_frame_and_an_engine_refusal_give_no_thumbnail(fake_media_engine):
    fake_media_engine.webp = b""
    assert thumb.generate_thumbnail_from_url("http://minio:9000/a.mp3") is None

    fake_media_engine.failure = errors.EngineMediaError("corrupt", status="INVALID_ARGUMENT")
    assert thumb.generate_thumbnail_from_url("http://minio:9000/bad.mp4") is None
    assert len(fake_media_engine.requests) == 2


def test_a_deployment_without_media_engine_gives_no_thumbnail(fake_media_engine):
    fake_media_engine.features = {"text.pii"}
    assert thumb.generate_thumbnail_from_url("http://minio:9000/v.mp4") is None
    assert fake_media_engine.requests == [], "nothing is sent to an engine without the feature"

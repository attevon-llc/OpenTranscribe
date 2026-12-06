"""``engine_client.media``: the backend's only way to probe, thumbnail and render media.

Against the fake ``Media`` service (``fixtures/fake_media_engine.py``): the reply mapping, the
rendition's size-and-digest check, and the refusal when no engine serves the feature. The real
child is proven by the engine's own tests (``ot-engine-audio/tests/ffmpeg_media.rs``).
"""

from __future__ import annotations

import hashlib
import io

import pytest

from app.engine_client import errors
from app.engine_client import media
from app.engine_client._gen import engine_pb2 as pb

SOURCE = media.presigned_source("http://minio:9000/media/a.avi?sig")


def test_a_probe_maps_streams_and_keeps_absent_values_absent(fake_media_engine):
    fake_media_engine.probe_reply = pb.MediaProbeResponse(
        format_name="avi",
        streams=[
            pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_VIDEO, codec="mpeg4"),
            pb.MediaStream(
                kind=pb.MEDIA_STREAM_KIND_AUDIO, codec="mp3", sample_rate=44100, channels=2
            ),
            pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_UNSPECIFIED, codec="mjpeg"),
        ],
    )

    probed = media.probe(SOURCE, timeout_s=5)

    assert probed.format_name == "avi"
    assert probed.major_brand is None and probed.duration is None
    assert [(s.kind, s.codec) for s in probed.streams] == [
        ("video", "mpeg4"),
        ("audio", "mp3"),
        ("data", "mjpeg"),
    ]
    assert (probed.streams[1].sample_rate, probed.streams[1].channels) == (44100, 2)
    assert probed.streams[0].channels is None
    assert fake_media_engine.requests[0].source.presigned_url == SOURCE.presigned_url


def test_a_rendition_is_written_and_its_digest_checked(fake_media_engine):
    out = io.BytesIO()

    written = media.render_rendition(
        SOURCE, out, audio_stream_index=1, bitrate_kbps=128, timeout_s=5
    )

    assert written == len(fake_media_engine.rendition)
    assert out.getvalue() == fake_media_engine.rendition
    request = fake_media_engine.requests[0]
    assert (request.audio_stream_index, request.bitrate_kbps) == (1, 128)


def test_a_rendition_that_does_not_match_its_digest_is_refused(fake_media_engine, monkeypatch):
    def tampered(request, *, timeout_s):
        return iter(
            [
                pb.RenderResponse(data=b"abc"),
                pb.RenderResponse(last=True, bytes=3, sha256=hashlib.sha256(b"xyz").hexdigest()),
            ]
        )

    monkeypatch.setattr(fake_media_engine, "media_render", tampered)
    with pytest.raises(errors.EngineInternalError, match="digest"):
        media.render_rendition(
            SOURCE, io.BytesIO(), audio_stream_index=None, bitrate_kbps=128, timeout_s=5
        )


def test_a_stream_without_its_last_chunk_is_refused(fake_media_engine, monkeypatch):
    monkeypatch.setattr(
        fake_media_engine,
        "media_render",
        lambda request, *, timeout_s: iter([pb.RenderResponse(data=b"abc")]),
    )
    with pytest.raises(errors.EngineInternalError, match="last chunk"):
        media.render_rendition(
            SOURCE, io.BytesIO(), audio_stream_index=None, bitrate_kbps=128, timeout_s=5
        )


def test_no_engine_and_no_feature_are_unavailable_and_send_nothing(fake_media_engine, monkeypatch):
    fake_media_engine.features = {"text.pii"}
    with pytest.raises(media.MediaUnavailableError):
        media.probe(SOURCE, timeout_s=5)

    monkeypatch.setattr(media, "engine_registered", lambda: False)
    with pytest.raises(media.MediaUnavailableError):
        media.thumbnail(
            SOURCE,
            media.ThumbnailSettings(
                seek_s=1.0,
                sample_fps=2,
                candidate_frames=20,
                black_percent=98,
                max_dimension=1280,
                quality=75,
            ),
            timeout_s=5,
        )
    assert fake_media_engine.requests == []

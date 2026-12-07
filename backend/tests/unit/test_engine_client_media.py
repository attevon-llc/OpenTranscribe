"""``engine_client.media``: the backend's only way to probe, thumbnail and render media.

Against the fake ``MediaService`` (``fixtures/fake_media_engine.py``): the reply mapping, the
size-and-digest check of a chunked file (``chunked.write_chunks``, shared by ``Render`` and
``Redact``), and the refusal when no engine serves the feature. The real
child is proven by the engine's own tests (``ot-engine-audio/tests/ffmpeg_media.rs``).
"""

from __future__ import annotations

import hashlib
import io

import pytest

from app.engine_client import errors
from app.engine_client import media
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.chunked import write_chunks

SOURCE = media.presigned_source("http://minio:9000/media/a.avi?sig")


def test_a_probe_maps_streams_and_keeps_absent_values_absent(fake_media_engine):
    fake_media_engine.probe_reply = pb.ProbeResponse(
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


def test_a_chunked_file_is_written_and_its_digest_checked():
    data = [b"abc", b"defg"]
    closing = pb.RenderResponse(last=True, bytes=7, sha256=hashlib.sha256(b"abcdefg").hexdigest())
    out = io.BytesIO()

    written = write_chunks(
        [*(pb.RenderResponse(data=d) for d in data), closing], out, what="rendition"
    )

    assert (written, out.getvalue()) == (7, b"abcdefg")


def test_a_chunked_file_that_does_not_match_its_digest_is_refused():
    tampered = [
        pb.RedactResponse(data=b"abc"),
        pb.RedactResponse(last=True, bytes=3, sha256=hashlib.sha256(b"xyz").hexdigest()),
    ]
    with pytest.raises(errors.EngineInternalError, match="digest"):
        write_chunks(tampered, io.BytesIO(), what="redacted copy")


def test_a_stream_without_its_last_chunk_is_refused():
    with pytest.raises(errors.EngineInternalError, match="last chunk"):
        write_chunks([pb.RenderResponse(data=b"abc")], io.BytesIO(), what="rendition")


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

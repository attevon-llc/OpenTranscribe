"""``engine_client.media``: the backend's only way to probe, thumbnail, render, stitch and draw media.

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


def test_a_probe_carries_the_tags_dimensions_and_rates_ffprobe_printed(fake_media_engine):
    fake_media_engine.probe_reply = pb.ProbeResponse(
        format_name="mov,mp4,m4a,3gp,3g2,mj2",
        format_long_name="QuickTime / MOV",
        duration_s=10.02,
        bit_rate=1_500_000,
        tags={"creation_time": "2023-12-25T14:30:45Z", "title": "Weekly sync"},
        streams=[
            pb.MediaStream(
                kind=pb.MEDIA_STREAM_KIND_VIDEO,
                index=0,
                codec="h264",
                width=1920,
                height=1080,
                frame_rate=29.97,
                frame_count=300,
                is_default=True,
            ),
            pb.MediaStream(
                kind=pb.MEDIA_STREAM_KIND_AUDIO,
                index=1,
                codec="aac",
                sample_rate=48000,
                channels=2,
                bits_per_sample=16,
                tags={"language": "por"},
            ),
        ],
    )

    probed = media.probe(SOURCE, timeout_s=5)

    assert probed.format_long_name == "QuickTime / MOV" and probed.bit_rate == 1_500_000
    assert probed.tags["title"] == "Weekly sync"
    video, audio = probed.streams
    assert (video.width, video.height, video.frame_rate, video.frame_count) == (
        1920,
        1080,
        29.97,
        300,
    )
    assert video.is_default and not audio.is_default
    assert (audio.bits_per_sample, dict(audio.tags), audio.index) == (16, {"language": "por"}, 1)
    assert probed.first("audio") is audio and probed.first("subtitle") is None


def test_a_wav_is_a_render_of_its_own_kind_and_its_digest_is_checked(fake_media_engine):
    out = io.BytesIO()

    written = media.render_wav(SOURCE, out, audio_stream_index=2, timeout_s=5)

    assert written == len(fake_media_engine.rendition)
    request = fake_media_engine.requests[0]
    assert (request.kind, request.audio_stream_index) == (pb.RENDER_KIND_WAV_16K_MONO, 2)
    assert request.bitrate_kbps == 0


def test_an_audio_export_asks_for_its_format_and_returns_the_engines_name_for_it(
    fake_media_engine,
):
    fake_media_engine.export_extension = "opus"
    fake_media_engine.export_content_type = "audio/opus"
    out = io.BytesIO()

    exported = media.render_audio_export(
        SOURCE, out, audio_format="original", audio_stream_index=1, timeout_s=5
    )

    assert exported == media.ExportedAudio(
        size=len(fake_media_engine.rendition), extension="opus", content_type="audio/opus"
    )
    assert out.getvalue() == fake_media_engine.rendition
    request = fake_media_engine.requests[0]
    assert request.kind == pb.RENDER_KIND_AUDIO_EXPORT
    assert request.audio_format == pb.AUDIO_EXPORT_FORMAT_ORIGINAL
    assert request.audio_stream_index == 1


def test_a_flac_export_needs_the_flac_feature_not_only_the_export(fake_media_engine):
    fake_media_engine.features.discard("media.audio_export.flac")
    with pytest.raises(media.MediaUnavailableError):
        media.render_audio_export(
            SOURCE, io.BytesIO(), audio_format="flac", audio_stream_index=None, timeout_s=5
        )
    assert fake_media_engine.requests == []

    fake_media_engine.features.add("media.audio_export.flac")
    fake_media_engine.export_extension = "flac"
    fake_media_engine.export_content_type = "audio/flac"
    exported = media.render_audio_export(
        SOURCE, io.BytesIO(), audio_format="flac", audio_stream_index=None, timeout_s=5
    )

    assert (exported.extension, exported.content_type) == ("flac", "audio/flac")
    assert fake_media_engine.requests[0].audio_format == pb.AUDIO_EXPORT_FORMAT_FLAC


def test_a_subtitle_mux_sends_the_text_and_the_container(fake_media_engine):
    out = io.BytesIO()

    written = media.render_subtitle_mux(
        SOURCE, b"1\n00:00:00,000 --> 00:00:01,000\nhi\n", out, container="mp4", timeout_s=5
    )

    assert written == len(fake_media_engine.rendition)
    request = fake_media_engine.requests[0]
    assert request.kind == pb.RENDER_KIND_SUBTITLE_MUX
    assert request.subtitle_container == pb.SUBTITLE_CONTAINER_MP4
    assert request.subtitles.startswith(b"1\n")


@pytest.mark.parametrize("missing", ["media.audio_export", "media.subtitle_mux"])
def test_the_new_renders_refuse_when_no_engine_serves_them(fake_media_engine, missing):
    fake_media_engine.features.discard(missing)
    with pytest.raises(media.MediaUnavailableError):
        if missing == "media.audio_export":
            media.render_audio_export(
                SOURCE, io.BytesIO(), audio_format="mp3", audio_stream_index=None, timeout_s=5
            )
        else:
            media.render_subtitle_mux(SOURCE, b"x", io.BytesIO(), container="mkv", timeout_s=5)
    assert fake_media_engine.requests == []


def test_a_stitch_sends_the_parts_in_order_as_scratch_sources(fake_media_engine):
    out = io.BytesIO()

    media.stitch(
        ["/scratch/opentranscribe/a.mp4", "/scratch/opentranscribe/b.mp4"],
        out,
        extension="mp4",
        timeout_s=5,
    )

    request = fake_media_engine.requests[0]
    assert [p.scratch_path for p in request.parts] == [
        "/scratch/opentranscribe/a.mp4",
        "/scratch/opentranscribe/b.mp4",
    ]
    assert request.extension == "mp4"
    assert out.getvalue() == fake_media_engine.rendition


def test_a_waveform_is_keyed_by_its_name_and_carries_the_stored_shape(fake_media_engine):
    fake_media_engine.waveform_reply = pb.WaveformResponse(
        audio_duration_s=12.5,
        waveform={
            "small": pb.WaveformResolution(
                data=[0, 255, 7], samples=3, duration=12.5, sample_rate=22050
            )
        },
    )

    drawn = media.waveform(SOURCE, audio_stream_index=None, timeout_s=5)

    assert drawn.duration == 12.5
    assert drawn.peaks["small"] == {
        "data": [0, 255, 7],
        "samples": 3,
        "duration": 12.5,
        "sample_rate": 22050,
    }
    request = fake_media_engine.requests[0]
    assert not request.HasField("audio_stream_index")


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

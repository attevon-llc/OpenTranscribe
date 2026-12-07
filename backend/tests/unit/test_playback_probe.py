"""``playback.probe``: the engine's ``Media.Probe`` answer as the facts the playback route reads.

DEFECT THIS CATCHES: the backend image ships no ffprobe since v0.8.0, yet the playback profile
was still probed by a Python ``subprocess`` (so every profile failed in the image), and a
mapping that read cover art as a picture would send every MP3 with artwork to a video transcode.
The replies are shaped as ffprobe prints those files; that the engine passes ffprobe's names on
unchanged is ``ot-engine-audio/tests/ffmpeg_media.rs``.
"""

from __future__ import annotations

import pytest

from app.engine_client import media as engine_media
from app.engine_client._gen import engine_pb2 as pb
from app.services.playback import decision as d
from app.services.playback import probe

pytestmark = pytest.mark.unit

_VIDEO = pb.MEDIA_STREAM_KIND_VIDEO
_AUDIO = pb.MEDIA_STREAM_KIND_AUDIO


def _probe(reply: pb.ProbeResponse) -> d.MediaProbe:
    return probe.media_probe(engine_media.probed_media(reply))


def test_an_h264_mp4_carries_the_facts_of_its_codec_string():
    facts = _probe(
        pb.ProbeResponse(
            format_name="mov,mp4,m4a,3gp,3g2,mj2",
            major_brand="isom",
            duration_s=10.02,
            streams=[
                pb.MediaStream(
                    kind=_VIDEO,
                    codec="h264",
                    width=1920,
                    height=1080,
                    frame_rate=30000 / 1001,
                    pix_fmt="yuv420p",
                    profile="High",
                    level=41,
                ),
                pb.MediaStream(
                    kind=_AUDIO, codec="aac", sample_rate=48000, channels=2, profile="LC"
                ),
            ],
        )
    )

    assert facts.formats == frozenset({"mov", "mp4", "m4a", "3gp", "3g2", "mj2"})
    assert (facts.video_codec, facts.audio_codec) == ("h264", "aac")
    assert (facts.width, facts.height, facts.fps) == (1920, 1080, 29.97)
    assert (facts.video_profile, facts.video_level, facts.pix_fmt) == ("High", 41, "yuv420p")
    assert (facts.audio_profile, facts.channels, facts.sample_rate) == ("LC", 2, 48000)
    assert (facts.major_brand, facts.duration) == ("isom", 10.02)
    assert d.codecs_mime(facts) == 'video/mp4; codecs="avc1.640029, mp4a.40.2"'


def test_cover_art_does_not_turn_audio_into_video():
    """An MP3 with embedded cover art has a video stream to ffprobe. It is still audio."""
    facts = _probe(
        pb.ProbeResponse(
            format_name="mp3",
            streams=[
                pb.MediaStream(kind=_AUDIO, codec="mp3", sample_rate=44100, channels=2),
                pb.MediaStream(kind=_VIDEO, codec="png", is_attached_picture=True),
            ],
        )
    )

    assert facts.video_codec is None
    assert d.classify(facts) is d.PlaybackRoute.DIRECT


def test_a_real_picture_after_the_cover_is_the_one_judged():
    facts = _probe(
        pb.ProbeResponse(
            format_name="matroska,webm",
            streams=[
                pb.MediaStream(kind=_VIDEO, codec="mjpeg", is_attached_picture=True),
                pb.MediaStream(kind=_VIDEO, codec="vp9", pix_fmt="yuv420p10le"),
                pb.MediaStream(kind=_AUDIO, codec="opus"),
            ],
        )
    )

    assert facts.video_codec == "vp9"
    assert d.codecs_mime(facts) == 'video/webm; codecs="vp09.00.10.10, opus"'


def test_facts_the_engine_did_not_know_stay_absent():
    facts = _probe(
        pb.ProbeResponse(
            format_name="avi",
            streams=[pb.MediaStream(kind=_VIDEO, codec="mpeg4")],
        )
    )

    assert facts.audio_codec is None and facts.duration is None and facts.major_brand is None
    assert facts.fps is None and facts.video_level is None and facts.pix_fmt is None
    assert d.classify(facts) is d.PlaybackRoute.HLS_VIDEO


def test_the_original_is_probed_in_the_engine_by_its_url(fake_media_engine):
    fake_media_engine.probe_reply = pb.ProbeResponse(
        format_name="avi",
        streams=[
            pb.MediaStream(kind=_VIDEO, codec="mpeg4"),
            pb.MediaStream(kind=_AUDIO, codec="mp3"),
        ],
    )

    facts = probe.probe_original("https://media.invalid/a.avi?sig", timeout_s=7)

    assert (facts.video_codec, facts.audio_codec) == ("mpeg4", "mp3")
    (request,) = fake_media_engine.requests
    assert request.source.presigned_url == "https://media.invalid/a.avi?sig"

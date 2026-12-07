"""Which route plays each upload format: the measured matrix, judged from real ffprobe output.

DEFECT THIS CATCHES: AIFF, WMA, ALAC and AVI uploads transcribed fine but never played; and a
video whose picture plays but whose sound does not ("picture, no sound": AC-3 in MKV, PCM in MOV)
was classified as playable. Every fixture is a real file ffmpeg generates at test time, so the
rules run against ffprobe's real output, not hand-written dicts.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.services.playback import decision as d
from tests.fixtures.playback_matrix import FIXTURES
from tests.fixtures.playback_matrix import HLS_AUDIO
from tests.fixtures.playback_matrix import HLS_COPY
from tests.fixtures.playback_matrix import HLS_VIDEO
from tests.fixtures.playback_matrix import OPTIONAL_FIXTURES

pytestmark = pytest.mark.skipif(
    shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None,
    reason="ffmpeg/ffprobe are required to generate and probe the media fixtures",
)


def _has_encoder(name: str) -> bool:
    out = subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, check=True
    ).stdout
    return name in out


def _generate(path: Path, args: list[str]) -> Path:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args, str(path)], check=True, timeout=60)
    return path


@pytest.fixture(scope="module")
def media(tmp_path_factory) -> dict[str, Path]:
    out: Path = tmp_path_factory.mktemp("playback_media")
    paths = {name: _generate(out / name, args) for name, (args, _, _) in FIXTURES.items()}
    for name, (encoder, args, _, _) in OPTIONAL_FIXTURES.items():
        if _has_encoder(encoder):
            paths[name] = _generate(out / name, args)
    return paths


def _probe(path: Path) -> d.MediaProbe:
    return d.probe_media(str(path))


@pytest.mark.parametrize("name", sorted(FIXTURES))
def test_measured_playability_matrix(media, name):
    """Each real file takes the route both browsers were measured to need."""
    assert d.classify(_probe(media[name])).value == FIXTURES[name][2]


def test_theora_is_transcoded_when_the_encoder_exists(media):
    if "theora.ogv" not in media:
        pytest.skip("this ffmpeg has no libtheora encoder")
    assert d.classify(_probe(media["theora.ogv"])) is d.PlaybackRoute.HLS_VIDEO


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        # A picture the engine cannot copy and no browser decodes keeps only its sound.
        ("v.avi", HLS_AUDIO),
        ("prores.mov", HLS_AUDIO),
        # A picture that is copied (not re-encoded) costs no encode, so it is not turned off:
        # its container or sound is fixed, its picture kept.
        ("v.ts", HLS_COPY),
        ("v.3gp", HLS_COPY),
        ("ac3.mkv", HLS_COPY),
        ("alac.mov", HLS_COPY),
        # Audio does not depend on the video setting.
        ("a.aiff", HLS_AUDIO),
        ("a.mp3", "direct"),
        ("v.mp4", "direct"),
    ],
)
def test_video_transcode_off_never_encodes_a_picture(media, name, expected):
    assert d.classify(_probe(media[name]), video_transcode="off").value == expected


def test_a_non_first_audio_track_always_leaves_direct(media):
    audio = _probe(media["a.mp3"])
    video = _probe(media["v.mp4"])
    assert d.classify(audio, audio_stream_index=1) is d.PlaybackRoute.HLS_AUDIO
    assert d.classify(video, audio_stream_index=1) is d.PlaybackRoute.HLS_COPY
    assert (
        d.classify(video, audio_stream_index=1, video_transcode="off") is d.PlaybackRoute.HLS_COPY
    )
    # Track 0 is the default track a browser plays, so it changes nothing.
    assert d.classify(video, audio_stream_index=0) is d.PlaybackRoute.DIRECT


def test_a_non_first_track_on_a_file_without_audio_is_ignored():
    probe = d.MediaProbe(formats=frozenset({"mp4"}), audio_codec=None, video_codec="h264")
    assert d.classify(probe, audio_stream_index=1) is d.PlaybackRoute.DIRECT


def test_cover_art_does_not_turn_audio_into_video(media, tmp_path):
    """An MP3 with embedded cover art has a video stream to ffprobe. It is still audio."""
    cover = tmp_path / "cover.png"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=red:s=32x32"]
        + ["-frames:v", "1", str(cover)],
        check=True,
        timeout=30,
    )
    tagged = tmp_path / "with_cover.mp3"
    subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-y", "-i", str(media["a.mp3"]), "-i", str(cover)]
        + ["-map", "0:a", "-map", "1:v", "-c", "copy", "-disposition:v", "attached_pic"]
        + [str(tagged)],
        check=True,
        timeout=30,
    )
    probe = _probe(tagged)

    assert probe.video_codec is None
    assert d.classify(probe) is d.PlaybackRoute.DIRECT


def test_a_video_without_sound_whose_picture_cannot_play_is_transcoded(media, tmp_path):
    silent = _generate(
        tmp_path / "silent.avi",
        ["-f", "lavfi", "-i", "testsrc=size=64x48:rate=10:duration=0.6", "-c:v", "mpeg4"],
    )
    probe = _probe(silent)
    assert probe.audio_codec is None
    assert d.classify(probe) is d.PlaybackRoute.HLS_VIDEO
    assert d.classify(probe, video_transcode="off") is d.PlaybackRoute.DIRECT


# --------------------------------------------------------------------------- the profile


def test_parse_ffprobe_reads_geometry_and_codec_facts(media):
    probe = _probe(media["v.mp4"])
    assert (probe.width, probe.height) == (64, 48)
    assert probe.fps == pytest.approx(10.0)
    assert probe.video_profile is not None
    assert probe.video_level is not None
    assert probe.pix_fmt == "yuv420p"


def test_frame_rate_fraction_and_unknown():
    assert d._frame_rate("30000/1001") == pytest.approx(29.97)
    assert d._frame_rate("0/0") is None
    assert d._frame_rate(None) is None


def test_the_real_h264_mp4_names_an_exact_rfc6381_type(media):
    mime = d.codecs_mime(_probe(media["v.mp4"]))
    assert mime is not None
    assert mime.startswith('video/mp4; codecs="avc1.')
    assert mime.endswith(', mp4a.40.2"')


@pytest.mark.parametrize(
    ("name", "expected"),
    [("a.mp3", "audio/mpeg"), ("a.wav", "audio/wav"), ("a.flac", "audio/flac")],
)
def test_bare_audio_containers_carry_no_codecs_parameter(media, name, expected):
    assert d.codecs_mime(_probe(media[name])) == expected


def test_hevc_in_mp4_names_the_hvc1_string():
    probe = d.MediaProbe(
        formats=frozenset({"mp4", "mov"}),
        audio_codec="aac",
        video_codec="hevc",
        video_profile="Main",
        video_level=120,
        audio_profile="LC",
    )
    assert d.classify(probe) is d.PlaybackRoute.DIRECT
    assert d.codecs_mime(probe) == 'video/mp4; codecs="hvc1.1.6.L120.B0, mp4a.40.2"'


def test_an_unnameable_codec_gives_no_type_so_the_client_trusts_the_server():
    probe = d.MediaProbe(
        formats=frozenset({"mp4"}),
        audio_codec="aac",
        video_codec="h264",
        video_profile="Some Future Profile",
        video_level=40,
    )
    assert d.codecs_mime(probe) is None


def test_webm_is_named_webm_and_matroska_x_matroska(media):
    webm = d.codecs_mime(_probe(media["v.webm"]))
    mkv = d.codecs_mime(_probe(media["v.mkv"]))
    assert webm is not None
    assert webm.startswith('video/webm; codecs="vp09.')
    assert mkv is not None
    assert mkv.startswith('video/x-matroska; codecs="avc1.')


def test_build_profile_records_both_settings_and_the_facts(media):
    profile = d.build_profile(_probe(media["v.avi"]), audio_stream_index=None)
    assert profile["v"] == d.PROFILE_VERSION
    assert profile["route"] == HLS_VIDEO
    assert profile["route_no_video"] == HLS_AUDIO
    assert (profile["vcodec"], profile["acodec"]) == ("mpeg4", "mp3")
    assert (profile["width"], profile["height"]) == (64, 48)
    assert profile["duration"] == pytest.approx(0.6, abs=0.2)
    assert profile["audio_stream_index"] is None


def test_the_admin_setting_picks_the_route_without_a_reprobe(media):
    profile = d.build_profile(_probe(media["v.avi"]))
    assert d.effective_route(profile, "auto") is d.PlaybackRoute.HLS_VIDEO
    assert d.effective_route(profile, "off") is d.PlaybackRoute.HLS_AUDIO


@pytest.mark.parametrize("profile", [None, {}, {"v": 1, "route": "nonsense"}])
def test_a_missing_or_broken_profile_plays_direct(profile):
    assert d.effective_route(profile, "auto") is d.PlaybackRoute.DIRECT
    assert d.effective_route(profile, "off") is d.PlaybackRoute.DIRECT


# --------------------------------------------------------------------------- the copy route


@pytest.mark.parametrize(
    ("codec", "expected"),
    [
        ("h264", d.PlaybackRoute.HLS_COPY),
        ("hevc", d.PlaybackRoute.HLS_COPY),
        ("vp9", d.PlaybackRoute.HLS_COPY),
        ("av1", d.PlaybackRoute.HLS_COPY),
        # VP8 has no MP4 sample entry; MPEG-4 Part 2, WMV and ProRes are decoded by no browser.
        ("vp8", d.PlaybackRoute.HLS_VIDEO),
        ("mpeg4", d.PlaybackRoute.HLS_VIDEO),
        ("prores", d.PlaybackRoute.HLS_VIDEO),
    ],
)
def test_only_a_picture_the_engine_can_copy_takes_the_copy_route(codec, expected):
    probe = d.MediaProbe(
        formats=frozenset({"avi"}), audio_codec="mp3", video_codec=codec, major_brand=None
    )
    assert d.classify(probe) is expected


def test_the_copy_type_names_the_original_picture_and_aac_in_mp4():
    probe = d.MediaProbe(
        formats=frozenset({"matroska", "webm"}),
        audio_codec="ac3",
        video_codec="h264",
        video_profile="High",
        video_level=31,
    )
    assert d.classify(probe) is d.PlaybackRoute.HLS_COPY
    assert d.copy_mime(probe) == 'video/mp4; codecs="avc1.64001F, mp4a.40.2"'
    assert d.build_profile(probe)["copy_mime"] == d.copy_mime(probe)


def test_there_is_no_copy_type_without_a_copyable_picture_or_an_exact_codec_string():
    assert (
        d.copy_mime(
            d.MediaProbe(formats=frozenset({"avi"}), audio_codec="mp3", video_codec="mpeg4")
        )
        is None
    )
    unknown_level = d.MediaProbe(
        formats=frozenset({"avi"}), audio_codec="mp3", video_codec="h264", video_profile="High"
    )
    assert d.copy_mime(unknown_level) is None

"""Which route plays each upload format: the measured tables of ``playback.decision``.

DEFECT THIS CATCHES: AIFF, WMA, ALAC and AVI uploads transcribed fine but never played; and a
video whose picture plays but whose sound does not ("picture, no sound": AC-3 in MKV, PCM in MOV)
was classified as playable. The probes below carry the names ffprobe prints for those files
(``format_name``, ``codec_name``, ``major_brand``, ``profile``, ``level``); the engine passes them
on unchanged (``ot-engine-audio/tests/ffmpeg_probe.rs::the_probe_reports_what_ffprobe_reports``)
and ``unit/playback/test_playback_probe.py`` maps its answer. The real files through the real engine are
the e2e matrix (``e2e/test_media_playback.py``).
"""

from __future__ import annotations

import pytest

from app.services.playback import decision as d

HLS_AUDIO = "hls_audio"
HLS_COPY = "hls_copy"
HLS_VIDEO = "hls_video"

_ISO = frozenset({"mov", "mp4", "m4a", "3gp", "3g2", "mj2"})
_MKV = frozenset({"matroska", "webm"})

#: Probes as ffprobe describes the measured matrix rows (``fixtures/playback_matrix.py``).
PROBES: dict[str, d.MediaProbe] = {
    "a.mp3": d.MediaProbe(formats=frozenset({"mp3"}), audio_codec="mp3", video_codec=None),
    "a.wav": d.MediaProbe(formats=frozenset({"wav"}), audio_codec="pcm_s16le", video_codec=None),
    "a.flac": d.MediaProbe(formats=frozenset({"flac"}), audio_codec="flac", video_codec=None),
    "a.aiff": d.MediaProbe(formats=frozenset({"aiff"}), audio_codec="pcm_s16be", video_codec=None),
    "v.mp4": d.MediaProbe(
        formats=_ISO,
        audio_codec="aac",
        video_codec="h264",
        major_brand="isom",
        video_profile="High",
        video_level=13,
        pix_fmt="yuv420p",
        audio_profile="LC",
    ),
    "v.webm": d.MediaProbe(
        formats=_MKV, audio_codec="opus", video_codec="vp9", pix_fmt="yuv420p", video_profile="0"
    ),
    "v.mkv": d.MediaProbe(
        formats=_MKV,
        audio_codec="aac",
        video_codec="h264",
        video_profile="High",
        video_level=13,
        audio_profile="LC",
    ),
    "v.avi": d.MediaProbe(
        formats=frozenset({"avi"}),
        audio_codec="mp3",
        video_codec="mpeg4",
        width=320,
        height=180,
        duration=5.0,
    ),
    "prores.mov": d.MediaProbe(
        formats=_ISO, audio_codec="pcm_s16le", video_codec="prores", major_brand="qt  "
    ),
    "v.ts": d.MediaProbe(formats=frozenset({"mpegts"}), audio_codec="aac", video_codec="h264"),
    "v.3gp": d.MediaProbe(formats=_ISO, audio_codec="aac", video_codec="h264", major_brand="3gp4"),
    "ac3.mkv": d.MediaProbe(formats=_MKV, audio_codec="ac3", video_codec="h264"),
    "alac.mov": d.MediaProbe(
        formats=_ISO, audio_codec="alac", video_codec="h264", major_brand="qt  "
    ),
    "silent.avi": d.MediaProbe(formats=frozenset({"avi"}), audio_codec=None, video_codec="mpeg4"),
}


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("a.mp3", "direct"),
        ("a.wav", "direct"),
        ("a.flac", "direct"),
        ("a.aiff", HLS_AUDIO),
        ("v.mp4", "direct"),
        ("v.webm", "direct"),
        ("v.mkv", "direct"),
        # No browser decodes MPEG-4 Part 2 or ProRes: picture and sound re-encoded.
        ("v.avi", HLS_VIDEO),
        ("prores.mov", HLS_VIDEO),
        # A picture a browser decodes in a container or with a sound it does not: copied.
        ("v.ts", HLS_COPY),
        ("v.3gp", HLS_COPY),
        ("ac3.mkv", HLS_COPY),
        ("alac.mov", HLS_COPY),
    ],
)
def test_measured_playability(name, expected):
    assert d.classify(PROBES[name]).value == expected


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
def test_video_transcode_off_never_encodes_a_picture(name, expected):
    assert d.classify(PROBES[name], video_transcode="off").value == expected


def test_a_non_first_audio_track_always_leaves_direct():
    audio = PROBES["a.mp3"]
    video = PROBES["v.mp4"]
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


def test_a_video_without_sound_whose_picture_cannot_play_is_transcoded():
    probe = PROBES["silent.avi"]
    assert d.classify(probe) is d.PlaybackRoute.HLS_VIDEO
    assert d.classify(probe, video_transcode="off") is d.PlaybackRoute.DIRECT


# --------------------------------------------------------------------------- the profile


def test_an_h264_mp4_names_an_exact_rfc6381_type():
    assert d.codecs_mime(PROBES["v.mp4"]) == 'video/mp4; codecs="avc1.64000D, mp4a.40.2"'


@pytest.mark.parametrize(
    ("name", "expected"),
    [("a.mp3", "audio/mpeg"), ("a.wav", "audio/wav"), ("a.flac", "audio/flac")],
)
def test_bare_audio_containers_carry_no_codecs_parameter(name, expected):
    assert d.codecs_mime(PROBES[name]) == expected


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


def test_webm_is_named_webm_and_matroska_x_matroska():
    assert d.codecs_mime(PROBES["v.webm"]) == 'video/webm; codecs="vp09.00.10.08, opus"'
    assert d.codecs_mime(PROBES["v.mkv"]) == 'video/x-matroska; codecs="avc1.64000D, mp4a.40.2"'


def test_build_profile_records_both_settings_and_the_facts():
    profile = d.build_profile(PROBES["v.avi"], audio_stream_index=None)
    assert profile["v"] == d.PROFILE_VERSION
    assert profile["route"] == HLS_VIDEO
    assert profile["route_no_video"] == HLS_AUDIO
    assert (profile["vcodec"], profile["acodec"]) == ("mpeg4", "mp3")
    assert (profile["width"], profile["height"]) == (320, 180)
    assert profile["duration"] == 5.0
    assert profile["audio_stream_index"] is None


def test_the_admin_setting_picks_the_route_without_a_reprobe():
    profile = d.build_profile(PROBES["v.avi"])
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

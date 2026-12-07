"""Choosing the audio track of a multi-track file (issue #1263): the stored list and playback.

The track list comes from the engine's probe (``test_probe_metadata.py`` covers its mapping) and
the engine decodes, renders and draws the track it is asked for (``ot-engine-audio/tests``
``ffmpeg_decode.rs`` and ``ffmpeg_media.rs``, against the pinned ffmpeg). What is checked here is
the rule over the stored list and the audio-download command, which still builds ffmpeg
arguments in Python (U-14) and so runs against a real two-track MKV: track 0 a mono 440 Hz
sine, track 1 a stereo 880 Hz sine. The dominant frequency says which track it read.
"""

import shutil
import subprocess

import numpy as np
import pytest

from app.services.playback_rendition import MediaProbe
from app.services.playback_rendition import PlaybackNeed
from app.services.playback_rendition import classify_playback
from app.utils.audio_stream import audio_map_args
from app.utils.audio_stream import language_mismatch
from app.utils.audio_stream import transcribed_track
from app.utils.audio_stream import validate_audio_stream_index

needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

SR = 16000
_PROBE = MediaProbe(
    formats=frozenset({"matroska"}),
    audio_codec="pcm_s16le",
    video_codec=None,
    channels=1,
    sample_rate=SR,
    duration=3.0,
)


def _hz(audio: np.ndarray, sr: int = SR) -> float:
    window = audio[: sr * 2]
    return float(np.argmax(np.abs(np.fft.rfft(window))) * sr / len(window))


@pytest.fixture(scope="module")
def two_track(tmp_path_factory) -> str:
    path = str(tmp_path_factory.mktemp("tracks") / "two_track.mkv")
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=3:sample_rate=16000",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=880:duration=3:sample_rate=16000",
            "-filter_complex",
            "[1:a]pan=stereo|c0=c0|c1=c0[st]",
            "-map",
            "0:a",
            "-map",
            "[st]",
            "-c:a",
            "pcm_s16le",
            "-metadata:s:a:0",
            "language=eng",
            "-metadata:s:a:1",
            "language=por",
            "-metadata:s:a:1",
            "title=Dublagem",
            "-disposition:a:0",
            "default",
            "-disposition:a:1",
            "0",
            path,
        ],
        check=True,
        timeout=60,
    )
    return path


def test_validate_index_against_stored_tracks():
    streams = [{"index": 0}, {"index": 1}]
    assert validate_audio_stream_index(1, streams)
    assert not validate_audio_stream_index(2, streams)
    assert not validate_audio_stream_index(-1, streams)
    assert validate_audio_stream_index(0, None)  # never probed: only the first can be claimed
    assert not validate_audio_stream_index(1, None)


def test_transcribed_track_defaults_to_first():
    streams = [{"index": 0, "language": "eng"}, {"index": 1, "language": "por"}]
    assert transcribed_track(streams, None) == streams[0]
    assert transcribed_track(streams, 1) == streams[1]
    assert transcribed_track(None, 1) is None


# --- the mismatch rule -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("detected", "tag", "expected"),
    [
        ("en", "por", True),  # the bug report: English expected, Portuguese track
        ("pt", "por", False),  # 639-1 vs 639-2 agree
        ("pt", "pt-BR", False),
        ("PT", "por", False),
        ("fr", "fra", False),
        ("fr", "fre", False),  # bibliographic spelling
        (None, "por", False),  # nothing detected: nothing to compare
        ("en", None, False),  # untagged track
        ("auto", "por", False),  # a detector's decline is not a language
    ],
)
def test_language_mismatch(detected, tag, expected):
    assert language_mismatch(detected, tag) is expected


# --- decode paths follow the chosen track ------------------------------------------------------


def test_map_args_name_the_chosen_audio_stream():
    assert audio_map_args() == ["-map", "0:a:0?"]
    assert audio_map_args(1) == ["-map", "0:a:1?"]


@needs_ffmpeg
def test_audio_download_command_reads_the_chosen_track(two_track, tmp_path):
    from app.services.audio_extraction import _build_audio_extract_command

    out = str(tmp_path / "dl.wav")
    cmd = _build_audio_extract_command("ffmpeg", two_track, out, ["-c:a", "pcm_s16le"], 1)
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    decoded = subprocess.run(
        ["ffmpeg", "-v", "quiet", "-i", out, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    assert _hz(np.frombuffer(decoded, dtype=np.float32)) == pytest.approx(880, abs=5)


def test_a_non_first_track_always_needs_a_rendition_a_browser_cannot_pick_it():
    playable_video = MediaProbe(
        formats=frozenset({"mp4"}), audio_codec="aac", video_codec="h264", channels=2
    )
    playable_audio = MediaProbe(formats=frozenset({"mp3"}), audio_codec="mp3", video_codec=None)
    assert classify_playback(playable_video) is PlaybackNeed.NONE
    assert classify_playback(playable_video, 0) is PlaybackNeed.NONE
    assert classify_playback(playable_video, 1) is PlaybackNeed.AUDIO_ONLY_PREVIEW
    assert classify_playback(playable_audio, 1) is PlaybackNeed.CONVERT_AUDIO

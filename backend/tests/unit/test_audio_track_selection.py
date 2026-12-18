"""Choosing the audio track of a multi-track file (issue #1263): the stored list and playback.

The track list comes from the engine's probe (``test_probe_metadata.py`` covers its mapping) and
the engine decodes, renders and draws the track it is asked for (``ot-engine-audio/tests``
``ffmpeg_decode.rs`` and ``ffmpeg_rendition.rs``, against the pinned ffmpeg). What is checked here is
the rule over the stored track list and the playback route a chosen track needs.
"""

import pytest

from app.services.playback.decision import MediaProbe
from app.services.playback.decision import PlaybackRoute
from app.services.playback.decision import classify
from app.utils.audio_stream import language_mismatch
from app.utils.audio_stream import transcribed_track
from app.utils.audio_stream import validate_audio_stream_index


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


# --- playback follows the chosen track ---------------------------------------------------------


def test_a_non_first_track_always_needs_hls_a_browser_cannot_pick_it():
    playable_video = MediaProbe(
        formats=frozenset({"mp4"}), audio_codec="aac", video_codec="h264", channels=2
    )
    playable_audio = MediaProbe(formats=frozenset({"mp3"}), audio_codec="mp3", video_codec=None)
    assert classify(playable_video) is PlaybackRoute.DIRECT
    assert classify(playable_video, 0) is PlaybackRoute.DIRECT
    assert classify(playable_video, 1) is PlaybackRoute.HLS_COPY
    assert classify(playable_audio, 1) is PlaybackRoute.HLS_AUDIO

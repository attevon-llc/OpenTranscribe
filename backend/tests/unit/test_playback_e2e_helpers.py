"""The browser-side playback checks that need no browser: session tokens and the sound predicate.

``tests/e2e/media_matrix.py`` reads the route from the traffic and picks the sound check by
engine. A token regex that misses, or a Firefox run asking Chromium's byte counter, would make
the matrix pass or fail for the wrong reason, and only a wave run would find out.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_PATH = Path(__file__).resolve().parents[1] / "e2e" / "media_matrix.py"
_spec = importlib.util.spec_from_file_location("media_matrix", _PATH)
assert _spec is not None and _spec.loader is not None
matrix = importlib.util.module_from_spec(_spec)
sys.modules["media_matrix"] = matrix
_spec.loader.exec_module(matrix)

BASE = "http://localhost:5174/api/files/f1/hls"


def traffic(*urls: str):
    return matrix.HlsTraffic(playlists=list(urls))


def test_a_page_with_no_playlist_request_played_direct() -> None:
    assert traffic().used_hls is False
    assert traffic().tokens == []


def test_tokens_are_distinct_and_in_request_order() -> None:
    seen = traffic(
        f"{BASE}/tokA/main.m3u8",
        f"{BASE}/tokA/main.m3u8",
        f"{BASE}/tokB/main.m3u8",
    )
    assert seen.used_hls is True
    assert seen.tokens == ["tokA", "tokB"]


def test_chromium_checks_decoded_bytes_and_firefox_the_audio_track() -> None:
    assert "webkitAudioDecodedByteCount" in matrix.sound_decoded_js("chromium")
    assert "mozHasAudio" in matrix.sound_decoded_js("firefox")
    assert "mozHasAudio" not in matrix.sound_decoded_js("chromium")
    assert "webkitAudioDecodedByteCount" not in matrix.sound_decoded_js("firefox")

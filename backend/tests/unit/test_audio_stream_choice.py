"""Every audio decode path left in Python must read the SAME track of a multi-track file (#1263).

The engine decodes, renders and draws a track by the index it is sent (``ot-engine-audio`` tests
``ffmpeg_decode.rs`` and ``ffmpeg_media.rs``); what remains here are the paths that still build
ffmpeg arguments in Python.

Track 0 is a mono 440 Hz sine, track 1 a stereo 880 Hz sine. With no ``-map`` ffmpeg picks the
stream with the most channels (track 1), while PyAV/faster-whisper reads the first stream
(track 0), so speakers were matched on audio that was never transcribed. The dominant frequency
of what each path decodes tells the tracks apart. Real ffmpeg/PyAV; only the models are absent.
"""

import ast
import pathlib
import shutil
import subprocess

import numpy as np
import pytest

from app.services.playback_rendition import MediaProbe
from app.utils.audio_stream import AUDIO_MAP_SPEC
from app.utils.audio_stream import audio_map_args

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

SR = 16000
_PROBE = MediaProbe(
    formats=frozenset({"matroska"}),
    audio_codec="pcm_s16le",
    video_codec=None,
    channels=1,
    sample_rate=SR,
    duration=3.0,
)
APP = pathlib.Path(__file__).resolve().parents[2] / "app"


def _dominant_hz(audio: np.ndarray, sr: int = SR) -> float:
    spec = np.abs(np.fft.rfft(audio[: sr * 2]))
    return float(np.argmax(spec) * sr / len(audio[: sr * 2]))


@pytest.fixture(scope="module")
def two_track(tmp_path_factory) -> str:
    path = str(tmp_path_factory.mktemp("two_track") / "two_track.mkv")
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
            "-disposition:a:0",
            "0",
            "-disposition:a:1",
            "default",
            path,
        ],
        check=True,
        timeout=60,
    )
    return path


def _pcm_hz(path: str) -> float:
    out = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "quiet",
            "-i",
            path,
            "-map",
            "0:a:0",
            "-f",
            "f32le",
            "-ac",
            "1",
            "-ar",
            str(SR),
            "-",
        ],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    return _dominant_hz(np.frombuffer(out, dtype=np.float32))


def test_fixture_really_has_two_differing_tracks(two_track):
    """Control: without -map ffmpeg really picks the other (stereo) track."""
    out = subprocess.run(
        ["ffmpeg", "-v", "quiet", "-i", two_track, "-f", "f32le", "-ac", "1", "-ar", str(SR), "-"],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    assert _dominant_hz(np.frombuffer(out, dtype=np.float32)) == pytest.approx(880, abs=5)
    assert _pcm_hz(two_track) == pytest.approx(440, abs=5)


def test_transcription_loader_reads_first_track(two_track):
    from app.transcription.audio import load_audio

    assert _dominant_hz(load_audio(two_track)) == pytest.approx(440, abs=5)


def test_audio_extraction_command_reads_first_track(two_track, tmp_path):
    from app.services.audio_extraction import _build_audio_extract_command

    out = str(tmp_path / "x.wav")
    cmd = _build_audio_extract_command("ffmpeg", two_track, out, ["-c:a", "pcm_s16le"])
    subprocess.run(cmd, check=True, capture_output=True, timeout=60)
    assert _pcm_hz(out) == pytest.approx(440, abs=5)


def test_pyav_default_index_matches_helper():
    """faster-whisper hard-codes ``decode(audio=0)``; fail loudly if an upgrade changes that."""
    import inspect

    import faster_whisper.audio as fw

    from app.utils.audio_stream import AUDIO_STREAM_INDEX

    assert f"audio={AUDIO_STREAM_INDEX})" in inspect.getsource(fw.decode_audio)
    assert audio_map_args() == ["-map", AUDIO_MAP_SPEC]


# --- structural guard: no ffmpeg audio call without the shared selector --------------------

GUARDED = [
    "transcription/audio.py",
    "services/playback_rendition.py",
    "services/audio_extraction.py",
]
_SELECTORS = {"audio_map_args", "AUDIO_MAP_SPEC", "audio_map_spec"}


def unselected_ffmpeg_functions(source: str) -> list[str]:
    """Names of functions that build/run ffmpeg audio decode without the shared selector."""
    bad = []
    for fn in ast.walk(ast.parse(source)):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        # Own body only: a nested def is judged on its own.
        nodes = [n for stmt in fn.body for n in ast.walk(stmt)]
        uses_ffmpeg = any(
            isinstance(n, ast.List)
            and any(isinstance(e, ast.Constant) and e.value == "-i" for e in n.elts)
            for n in nodes
        )
        uses_selector = any(
            (isinstance(n, ast.Name) and n.id in _SELECTORS)
            or (isinstance(n, ast.Attribute) and n.attr in _SELECTORS)
            for n in nodes
        )
        if uses_ffmpeg and not uses_selector:
            bad.append(fn.name)
    return bad


def test_guard_must_fire_on_unselected_call():
    src = 'def f(p):\n    return ["ffmpeg", "-i", p, "-f", "f32le", "-"]\n'
    assert unselected_ffmpeg_functions(src) == ["f"]


def test_guard_must_stay_clean_with_selector():
    src = 'def f(p):\n    return ["ffmpeg", "-i", p, *audio_map_args(), "-"]\n'
    assert unselected_ffmpeg_functions(src) == []


@pytest.mark.parametrize("rel", GUARDED)
def test_decode_modules_always_select_the_shared_stream(rel):
    assert unselected_ffmpeg_functions((APP / rel).read_text()) == []

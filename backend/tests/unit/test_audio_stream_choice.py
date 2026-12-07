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


def test_pyav_default_index_matches_helper():
    """faster-whisper hard-codes ``decode(audio=0)``; fail loudly if an upgrade changes that."""
    import inspect

    import faster_whisper.audio as fw

    from app.utils.audio_stream import AUDIO_STREAM_INDEX

    assert f"audio={AUDIO_STREAM_INDEX})" in inspect.getsource(fw.decode_audio)


# --- structural guard: no Python code starts ffmpeg ---------------------------------------


def ffmpeg_launchers(source: str) -> list[int]:
    """Line numbers of an ffmpeg/ffprobe argument list or ``shutil.which`` lookup. Pure."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.List)
            and node.elts
            and isinstance(node.elts[0], ast.Constant)
            and node.elts[0].value in ("ffmpeg", "ffprobe")
        ):
            found.append(node.lineno)
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "which"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and node.args[0].value in ("ffmpeg", "ffprobe")
        ):
            found.append(node.lineno)
    return found


def test_guard_must_fire_on_an_ffmpeg_argument_list_and_a_path_lookup():
    src = 'def f(p):\n    x = shutil.which("ffprobe")\n    return ["ffmpeg", "-i", p, "-"]\n'
    assert ffmpeg_launchers(src) == [2, 3]


def test_guard_must_stay_clean_on_code_that_only_names_the_tool():
    assert ffmpeg_launchers('stage = "ffmpeg"\nlog("ffmpeg failed")\n') == []


def test_no_python_module_of_the_app_starts_ffmpeg():
    """The engine's sandboxed child is the only place ffmpeg runs (DR-4)."""
    launching = {
        str(path.relative_to(APP)): lines
        for path in APP.rglob("*.py")
        if (lines := ffmpeg_launchers(path.read_text(encoding="utf-8")))
    }
    assert launching == {}

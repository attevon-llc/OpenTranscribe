"""The whole-file hypothesis layout both Whisper engines write (scripts/wn_oracle/wn_hyp_files.py).

`ot-whisper-bench transcribe` decodes the windows the faster-whisper oracle dumps, so the dump
must hold exactly what the pipeline decoded (the segment-to-window mapping refuses anything
else), the s16 audio must be a lossless copy, and the timing and token side files must merge by
recording so a corpus decoded in two calls ends with one file per system.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[3]
_DIR = _REPO / "scripts" / "wn_oracle"
if str(_DIR) not in sys.path:
    sys.path.insert(0, str(_DIR))

import wn_hyp_files as files


def _meta(*offsets: float) -> list[dict[str, float]]:
    return [{"offset": o, "duration": 1.0} for o in offsets]


def test_the_windows_doc_carries_what_transcribe_reads() -> None:
    doc = files.file_windows_doc(
        recording_id="ES2004a",
        audio_sha256="ab",
        samples=48_000,
        prompt=(50258, 50259, 50360, 50364),
        suppress_tokens=(50362, 1, 50362),
        vad={"min_silence_duration_ms": 160},
        meta=_meta(0.5, 2.0),
        ranges=[[(8000, 16000), (20000, 24000)], [(32000, 48000)]],
        model="turbo",
        language="en",
    )
    assert doc["schema"] == "ot-wn-file-windows/v1"
    assert doc["sample_rate"] == 16000 and doc["samples"] == 48_000 and doc["pcm"] == "audio.s16"
    assert doc["prompt"] == [50258, 50259, 50360, 50364]
    assert doc["suppress_tokens"] == [1, 50362], "sorted and unique"
    assert doc["windows"][0] == {
        "offset": 0.5,
        "duration": 1.0,
        "ranges": [[8000, 16000], [20000, 24000]],
    }
    json.dumps(doc)  # plain JSON types only


def test_meta_and_ranges_must_pair_up() -> None:
    with pytest.raises(ValueError):
        files.file_windows_doc(
            recording_id="r", audio_sha256=None, samples=1, prompt=[1], suppress_tokens=[],
            vad={}, meta=_meta(0.0, 1.0), ranges=[[(0, 1)]], model="m", language="en",
        )  # fmt: skip


def test_pcm_is_the_exact_s16_of_decode_audio_floats() -> None:
    s16 = np.array([-32768, -1, 0, 1, 12345, 32767], dtype=np.int16)
    audio = s16.astype(np.float32) / 32768.0  # faster_whisper.audio.decode_audio
    out = files.pcm_s16(audio)
    assert out.dtype == np.dtype("<i2") and np.array_equal(out, s16)


@pytest.mark.parametrize("bad", [[0.5 / 32768.0], [1.0], [-1.5]])
def test_pcm_refuses_audio_that_is_not_s16(bad: list[float]) -> None:
    with pytest.raises(ValueError):
        files.pcm_s16(np.array(bad, dtype=np.float32))


def _seek(offset: float) -> int:
    """``Segment.seek`` of a window: ``int(offset * frames_per_second)`` (``transcribe.py`` forward)."""
    return int(offset * files.FRAMES_PER_SECOND)


def test_one_segment_per_window_maps_to_its_tokens() -> None:
    meta = _meta(0.5, 2.12345)
    got = files.tokens_by_window([(_seek(0.5), (1, 2)), (_seek(2.12345), [3])], meta)
    assert got == [[1, 2], [3]]


@pytest.mark.parametrize(
    "segments",
    [
        [(50, [1])],  # a window without its segment
        [(50, [1]), (200, [2]), (300, [3])],  # a split window
        [(50, [1]), (250, [2])],  # a segment of another window
        [(51, [1]), (200, [2])],  # one frame off: the window is not the one dumped
    ],
)
def test_segments_that_are_not_the_dumped_windows_are_refused(
    segments: list[tuple[int, list[int]]],
) -> None:
    with pytest.raises(ValueError):
        files.tokens_by_window(segments, _meta(0.5, 2.0))


def test_a_first_word_moved_before_its_window_still_identifies_the_window() -> None:
    """faster-whisper 1.2.1 can start a window's first word before the window's first chunk.

    ``add_word_timestamps`` sets the first word after a pause to ``end - 2 * median duration``
    (``transcribe.py``), which can reach into the silence before the window, and
    ``restore_speech_timestamps`` maps it with its chunk's silence. This is the shape of
    ES2004a window 1 of arm A1/fw: window at 22.272 s of the packed audio, first chunk at 80.08 s
    of the file, first word restored to 79.84 s. The word start is word timing, not window
    identity; ``Segment.seek`` is the window identity and ``restore_speech_timestamps`` leaves it.
    """
    from faster_whisper.transcribe import Segment
    from faster_whisper.transcribe import Word
    from faster_whisper.transcribe import restore_speech_timestamps

    chunks = [{"start": 168_192, "end": 248_832}, {"start": 1_281_280, "end": 1_516_288}]
    # packed audio: chunk 0 is 5.04 s, so window 1 opens at 5.04 s of packed time
    offset = (chunks[0]["end"] - chunks[0]["start"]) / files.SAMPLE_RATE
    word = Word(start=offset - 0.24, end=offset + 0.64, word=" Okay.", probability=0.9)
    segment = Segment(
        id=1, seek=_seek(offset), start=word.start, end=word.end, text=" Okay.",
        tokens=[7], avg_logprob=0.0, compression_ratio=1.0, no_speech_prob=0.0,
        words=[word], temperature=0.0,
    )  # fmt: skip
    (restored,) = restore_speech_timestamps([segment], chunks, files.SAMPLE_RATE)
    first_chunk = chunks[1]["start"] / files.SAMPLE_RATE
    assert restored.start < first_chunk, "the restored start lies before the window's first chunk"
    meta = [
        {"offset": 0.0, "duration": offset},
        {"offset": offset, "duration": 14.688, "ranges": [[chunks[1]["start"], chunks[1]["end"]]]},
    ]
    got = files.tokens_by_window([(0, [1]), (restored.seek, restored.tokens)], meta)
    assert got == [[1], [7]]


def test_side_files_merge_by_recording_outside_the_scored_directory(tmp_path: Path) -> None:
    files.merge_timing(tmp_path, "s", [{"recording_id": "b", "audio_s": 2.0, "wall_s": 1.0}])
    files.merge_tokens(tmp_path, "s", {"b": [[1]]})
    files.merge_timing(
        tmp_path,
        "s",
        [
            {"recording_id": "a", "audio_s": 1.0, "wall_s": 0.5},
            {"recording_id": "b", "audio_s": 2.0, "wall_s": 0.25},
        ],
    )
    files.merge_tokens(tmp_path, "s", {"a": [[2, 3]]})
    timing = json.loads((tmp_path / "timing.s.json").read_text())
    assert timing["system"] == "s"
    assert [(f["recording_id"], f["wall_s"]) for f in timing["files"]] == [("a", 0.5), ("b", 0.25)]
    tokens = json.loads((tmp_path / "tokens.s.json").read_text())
    assert tokens["recordings"] == {"a": [[2, 3]], "b": [[1]]}
    assert not (tmp_path / "s").exists(), "side files never go into the scored directory"


def test_the_oracle_selects_recordings_by_id(tmp_path: Path) -> None:
    oracle = importlib.import_module("oracle_real_faster_whisper")
    manifest = tmp_path / "files.json"
    manifest.write_text(
        json.dumps(
            {
                "files": [
                    {"recording_id": "ES2004a", "filename": "ami/audio/ES2004a.Mix-Headset.wav"},
                    {"filename": "ami/audio/IS1009a.Mix-Headset.wav"},
                ]
            }
        )
    )
    every = oracle.selected_files(manifest, None)
    assert [oracle.entry_recording(e) for e in every] == ["ES2004a", "IS1009a"]
    picked = oracle.selected_files(manifest, "IS1009a")
    assert [oracle.entry_recording(e) for e in picked] == ["IS1009a"]
    with pytest.raises(SystemExit, match="no recording"):
        oracle.selected_files(manifest, "ES2004a,EN2001a")


_LEG_COMMON = _DIR / "leg-common.sh"
_SCORER = _REPO / "scripts" / "score_asr_parity.py"


def _system_dir(out: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    script = f'source "{_LEG_COMMON}"; LEG_DRY_RUN="${{1:-0}}"; leg_system_dir "{out}"'
    return subprocess.run(
        ["bash", "-c", script, "bash", *extra], capture_output=True, text=True, timeout=30
    )


def _hyp_out(tmp_path: Path) -> Path:
    """A hypothesis run's ``--out`` as both engines lay it out, with one scored recording."""
    out = tmp_path / "hyp-beam5"
    (out / "sys").mkdir(parents=True)
    (out / "windows" / "REC1").mkdir(parents=True)
    words = [{"w": "hello", "start": 1.0, "end": 1.4, "speaker": None}]
    (out / "sys" / "REC1.json").write_text(json.dumps({
        "schema": "ot-parity-hyp/v1", "recording_id": "REC1", "system": "sys", "system_meta": {},
        "audio_sha256": None, "duration_s": 10.0, "words": words, "turns": [],
    }))  # fmt: skip
    files.merge_timing(out, "sys", [{"recording_id": "REC1", "audio_s": 10.0, "wall_s": 1.0}])
    files.merge_tokens(out, "sys", {"REC1": [[1]]})
    return out


def test_the_leg_scores_the_system_directory_not_the_run_directory(tmp_path: Path) -> None:
    out = _hyp_out(tmp_path)
    refs = tmp_path / "refs"
    refs.mkdir()
    (refs / "REC1.json").write_text(json.dumps({
        "schema": "ot-parity-ref/v1", "recording_id": "REC1", "corpus": "ami",
        "words": [{"w": "hello", "start": 1.0, "end": 1.4, "speaker": "A"}],
        "turns_rttm": "REC1.rttm", "scored_region": [0.0, 10.0],
    }))  # fmt: skip

    def score(hyp: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(_SCORER), "--hyp", str(hyp), "--ref", str(refs),
             "--out", str(tmp_path / "scores.json")],
            capture_output=True, text=True, timeout=60,
        )  # fmt: skip

    whole = score(out)
    assert whole.returncode == 2, "the run directory holds side files, not hypotheses"
    resolved = _system_dir(out)
    assert resolved.returncode == 0, resolved.stderr
    assert resolved.stdout.strip() == str(out / "sys")
    done = score(Path(resolved.stdout.strip()))
    assert done.returncode == 0, done.stderr
    assert json.loads((tmp_path / "scores.json").read_text())["aggregate"]["wer"]["value"] == 0.0


def test_the_system_directory_must_be_exactly_one(tmp_path: Path) -> None:
    out = _hyp_out(tmp_path)
    (out / "other").mkdir()
    (out / "other" / "REC1.json").write_text("{}")
    two = _system_dir(out)
    assert two.returncode == 2 and "other" in two.stderr and "sys" in two.stderr
    none = _system_dir(tmp_path / "missing")
    assert none.returncode == 2
    planned = _system_dir(tmp_path / "missing", "1")
    assert planned.returncode == 0 and planned.stdout.strip() == f"{tmp_path}/missing/<system>"

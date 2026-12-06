"""Supplied speech regions for the faster-whisper oracle (scripts/wn_oracle/wn_regions.py).

The oracle keeps the pipeline's packing and word-time restoration and replaces only the VAD
stage, so the windows it decodes are the ones ``regions.py windows`` wrote.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from unittest import mock

import numpy as np
import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO / "scripts"
for _path in (_SCRIPTS, _SCRIPTS / "wn_oracle"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import wn_regions
import wn_windows
from vad_source import inputs
from vad_source import regions

SR = 16000


def _regions_entry(n: int, *chunks: tuple[int, int]) -> dict:
    return {"samples": n, "chunks": [{"start": a, "end": b} for a, b in chunks]}


def test_regions_replace_only_the_vad_stage_and_put_it_back(tmp_path: Path) -> None:
    transcribe = importlib.import_module("faster_whisper.transcribe")
    original = transcribe.get_speech_timestamps
    entry = _regions_entry(48_000, (0, 16_000), (32_000, 48_000))
    with wn_regions.replaces_vad(entry):
        got = transcribe.get_speech_timestamps(np.zeros(48_000, dtype=np.float32), object())
        assert got == entry["chunks"]
        with pytest.raises(ValueError, match="48000 samples"):
            transcribe.get_speech_timestamps(np.zeros(10, dtype=np.float32), object())
    assert transcribe.get_speech_timestamps is original


@pytest.mark.parametrize(
    "chunks, message",
    [
        (((100, 50),), "out of order"),
        (((0, 10), (5, 20)), "out of order"),
        (((0, 31 * 16_000),), "longer than 30 s"),
        (((0, 10_000_000),), "out of order or bounds"),
    ],
)
def test_a_bad_regions_file_is_refused(tmp_path: Path, chunks, message: str) -> None:
    path = tmp_path / "regions.json"
    doc = {"schema": wn_regions.SCHEMA, "recordings": {"R": _regions_entry(32 * 16_000, *chunks)}}
    path.write_text(json.dumps(doc))
    with pytest.raises(ValueError, match=message):
        wn_regions.load(path)
    path.write_text(json.dumps({"schema": "other/v1", "recordings": {}}))
    with pytest.raises(ValueError, match="schema"):
        wn_regions.load(path)


def test_a_recording_without_regions_is_an_error_not_a_silent_silero_pass() -> None:
    with pytest.raises(SystemExit, match="no speech regions"):
        wn_regions.chunks_of({"recordings": {}}, "ES2004a")


def test_the_regions_the_study_writes_load_and_replay_the_same_chunks(tmp_path: Path) -> None:
    dump = tmp_path / "dump" / "REC"
    dump.mkdir(parents=True)
    n = 71 * SR
    (dump / inputs.PCM_FILE).write_bytes(b"\0\0" * n)
    frames = int(70.0 / 0.016875)
    from vad_source import activity

    track = activity.Activity(np.ones(frames, dtype=np.int64), np.ones(frames))
    rec = inputs.RecordingInput(
        dataset="ami", recording_id="REC", audio_sha256="ab" * 32, n_samples=n, activity=track,
        region=(0.0, 71.0), turns=[], word_intervals=[], word_midpoints=[],
        template={"prompt": [1], "suppress_tokens": [], "model": "m", "language": "en", "windows": []},
        dump_dir=dump,
    )  # fmt: skip
    regions.write_arm(rec, "A1/fw", tmp_path / "arms")
    doc = wn_regions.load(tmp_path / "arms" / "A1-fw" / "regions.json")
    entry = wn_regions.chunks_of(doc, "REC")
    assert entry["samples"] == n and len(entry["chunks"]) >= 3
    with wn_regions.replaces_vad(entry):
        got = importlib.import_module("faster_whisper.transcribe").get_speech_timestamps(
            np.zeros(n, dtype=np.float32), object()
        )
    assert got == entry["chunks"]


class _CutError(Exception):
    """Raised by the spy once the pipeline has cut its windows, before any model is needed."""


def test_the_real_pipeline_decodes_exactly_the_windows_the_file_lists(tmp_path: Path) -> None:
    """``BatchedInferencePipeline.transcribe`` cuts the audio and the windows file says where.

    Runs faster-whisper's own ``transcribe`` up to its ``collect_chunks`` call (a stub model; the
    spy stops it there) with the regions swapped in, and compares what it cut with the offsets,
    durations and sample ranges ``regions.write_arm`` wrote: same windows, same audio.
    """
    import logging
    from types import SimpleNamespace

    transcribe = importlib.import_module("faster_whisper.transcribe")
    n = 130 * SR
    # pauses of 0.5 s to 12 s; the packed total is far over 30 s, so there are several windows
    chunks = [(i * 9 * SR, i * 9 * SR + (4 + i % 3) * SR) for i in range(14)]
    entry = _regions_entry(n, *chunks)
    audio = np.arange(n, dtype=np.float32)  # sample i holds the value i: a cut is identifiable
    cut: dict[str, list] = {}
    real = transcribe.collect_chunks

    def spy(arr, clips, *args, **kwargs):
        cut["audio"], cut["meta"] = real(arr, clips, *args, **kwargs)
        raise _CutError

    stub = SimpleNamespace(
        feature_extractor=SimpleNamespace(sampling_rate=SR, chunk_length=30),
        model=SimpleNamespace(is_multilingual=True),
        logger=logging.getLogger("stub"),
    )
    pipe = transcribe.BatchedInferencePipeline(stub)
    with (
        wn_regions.replaces_vad(entry),
        mock.patch.object(transcribe, "collect_chunks", spy),
        pytest.raises(_CutError),
    ):
        pipe.transcribe(audio, language="en", word_timestamps=True, without_timestamps=True)

    ranges, meta = wn_windows.window_ranges(n, entry["chunks"])
    assert len(meta) >= 3
    assert [(m["offset"], m["duration"]) for m in cut["meta"]] == [
        (m["offset"], m["duration"]) for m in meta
    ]
    for decoded, window in zip(cut["audio"], ranges, strict=True):
        assert np.array_equal(decoded, np.concatenate([audio[a:b] for a, b in window]))

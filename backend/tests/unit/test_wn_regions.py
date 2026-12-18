"""Supplied speech regions for the faster-whisper oracle (scripts/bench/wn_oracle/wn_regions.py).

The oracle keeps the pipeline's packing and word-time restoration and replaces only the VAD
stage, so the windows it decodes are the ones ``regions.py windows`` wrote.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPTS = _REPO / "scripts"
for _path in (_SCRIPTS, _SCRIPTS / "wn_oracle"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

import wn_regions

SR = 16000


def _regions_entry(n: int, *chunks: tuple[int, int]) -> dict:
    return {"samples": n, "chunks": [{"start": a, "end": b} for a, b in chunks]}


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

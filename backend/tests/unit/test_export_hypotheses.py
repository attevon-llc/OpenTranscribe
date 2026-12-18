"""export_hypotheses turns a benchmark run's transcripts into ot-parity-hyp/v1 files."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

_SCRIPTS = Path(__file__).resolve().parents[3] / "scripts" / "bench"
U1 = "00000000-0000-0000-0000-000000000001"
U2 = "00000000-0000-0000-0000-000000000002"
U3 = "00000000-0000-0000-0000-000000000003"


@pytest.fixture(scope="module")
def exporter() -> ModuleType:
    sys.path.insert(0, str(_SCRIPTS))
    try:
        return importlib.import_module("export_hypotheses")
    finally:
        sys.path.remove(str(_SCRIPTS))


_MAP = {
    "files": [
        {
            "recording_id": "ES2004a",
            "filename": "ami/audio/ES2004a.Mix-Headset.wav",
            "sha256": "a" * 64,
            "duration_s": 1049.2,
        },
        {
            "recording_id": "ES2004b",
            "filename": "ami/audio/ES2004b.Mix-Headset.wav",
            "sha256": "b" * 64,
            "duration_s": 900.0,
        },
    ]
}


def _metrics(*files: tuple[str, str, str]) -> dict:
    return {
        "files": [{"uuid": u, "filename": f, "status": s, "batch_size": 1} for u, f, s in files]
    }


def _row(label_words: list[tuple[str, float, float | None, str]]) -> list[list[str]]:
    segments = [
        {
            "start": 1.0,
            "end": 2.0,
            "speaker": spk,
            "words": [{"word": w, "start": s, "end": e, "score": 0.9}],
        }
        for w, s, e, spk in label_words
    ]
    payload = {
        "duration": 1049.2,
        "file_hash": "a" * 64,
        "asr_provider": "local",
        "asr_model": "large-v3-turbo",
        "diarization_provider": "pyannote",
        "segments": segments,
    }
    return [[json.dumps(payload)]]


def test_export_maps_filenames_to_recordings(exporter, tmp_path):
    calls: list[str] = []

    def fake_query(sql: str) -> list[list[str]]:
        calls.append(sql)
        rows = _row(
            [
                ("okay", 1.23, 1.51, "SPEAKER_00"),
                ("so", 1.6, None, "SPEAKER_00"),
                ("yeah", 2.0, 2.2, "SPEAKER_01"),
            ]
        )
        if U2 in sql:
            payload = json.loads(rows[0][0])
            payload["file_hash"] = "b" * 64
            rows = [[json.dumps(payload)]]
        return rows

    metrics = _metrics(
        (U1, "ami/audio/ES2004a.Mix-Headset.wav", "completed"),
        (U2, "ami/audio/ES2004b.Mix-Headset.wav", "completed"),
        (U3, "ami/audio/ES2004c.Mix-Headset.wav", "error"),
    )
    written = exporter.export_all(metrics, _MAP, "sys-a", tmp_path, fake_query, commit="abc123")

    assert sorted(p.name for p in written) == ["ES2004a.json", "ES2004b.json"]
    assert len(calls) == 2  # one query per exported file, not per segment
    doc = json.loads((tmp_path / "ES2004a.json").read_text())
    assert doc["schema"] == "ot-parity-hyp/v1"
    assert doc["recording_id"] == "ES2004a"
    assert doc["system"] == "sys-a"
    assert doc["system_meta"] == {
        "commit": "abc123",
        "asr_provider": "local",
        "asr_model": "large-v3-turbo",
        "diarization_provider": "pyannote",
    }
    assert doc["audio_sha256"] == "a" * 64
    assert doc["words"][0] == {
        "w": "okay",
        "start": 1.23,
        "end": 1.51,
        "speaker": "SPEAKER_00",
        "p": 0.9,
    }
    assert doc["words"][1]["end"] is None
    assert [t["speaker"] for t in doc["turns"]] == ["SPEAKER_00", "SPEAKER_00", "SPEAKER_01"]


def test_export_refuses_a_file_that_is_not_the_corpus_audio(exporter, tmp_path):
    def wrong_hash(_sql: str) -> list[list[str]]:
        row = json.loads(_row([("hi", 1.0, 1.1, "SPEAKER_00")])[0][0])
        row["file_hash"] = "f" * 64
        return [[json.dumps(row)]]

    metrics = _metrics((U1, "ami/audio/ES2004a.Mix-Headset.wav", "completed"))
    with pytest.raises(exporter.ExportError, match="sha256"):
        exporter.export_all(metrics, _MAP, "s", tmp_path, wrong_hash, commit="c")


def test_export_fails_when_no_uploaded_file_matches_the_map(exporter, tmp_path):
    metrics = _metrics((U1, "elsewhere.wav", "completed"))
    with pytest.raises(exporter.ExportError, match="no completed file"):
        exporter.export_all(metrics, _MAP, "s", tmp_path, lambda _s: [], commit="c")


def test_export_fails_when_the_query_returns_nothing(exporter, tmp_path):
    metrics = _metrics((U1, "ami/audio/ES2004a.Mix-Headset.wav", "completed"))
    with pytest.raises(exporter.ExportError, match=U1):
        exporter.export_all(metrics, _MAP, "s", tmp_path, lambda _s: [], commit="c")


def test_export_rejects_a_malformed_uuid_before_building_sql(exporter, tmp_path):
    metrics = _metrics(
        ("1'; DROP TABLE media_file;--", "ami/audio/ES2004a.Mix-Headset.wav", "completed")
    )
    with pytest.raises(exporter.ExportError, match="malformed"):
        exporter.export_all(metrics, _MAP, "s", tmp_path, lambda _s: [], commit="c")

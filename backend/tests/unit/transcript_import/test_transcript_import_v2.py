"""The OpenTranscribe JSON v2 reader (plan 11.2, 12): export, then parse, loses nothing.

The document under test is written by the REAL exporter (``services/transcript_export_json
.build_json``), not by a fixture that could drift from it, and read by the registry's
``ot_json`` parser. Every field the plan names is asserted PRESENT, not only equal (a reader that
dropped ``words`` would still equal an empty expectation).
"""

from __future__ import annotations

import json

import pytest

from app.schemas.transcript_export_v2 import ExportFile
from app.schemas.transcript_export_v2 import ExportSpeaker
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.parsers.registry import get_parser
from app.services.transcripts.transcript_export_json import build_json

pytestmark = pytest.mark.unit

SPEAKERS = [
    ExportSpeaker(key="spk_1", label="SPEAKER_00", display_name="Sarah Chen"),
    ExportSpeaker(key="spk_2", label="SPEAKER_01", display_name=None),
]
KEYS = {10: "spk_1", 11: "spk_2"}
SUMMARY = {
    "bluf": "Ship on Friday.",
    "metadata": {
        "template": {
            "uuid": "0192a000-0000-7000-8000-000000000001",
            "name": "Standup",
            "content_type": "standup",
            "prompt_text_sha256": "a" * 64,
        },
        "processing_time_ms": 1234,
    },
}


def _segments() -> list[dict]:
    return [
        {
            "start_time": 0.0,
            "end_time": 4.1,
            "speaker_id": 10,
            "text": "Good morning everyone.",
            "words": [
                {"word": "Good", "start": 0.0, "end": 0.4},
                {"word": "morning", "start": 0.5, "end": 1.1},
            ],
        },
        {"start_time": 4.1, "end_time": 7.0, "speaker_id": 11, "text": "Morning.", "words": None},
        {"start_time": 7.0, "end_time": 9.5, "speaker_id": None, "text": "Static.", "words": None},
    ]


def export(*, summary=SUMMARY, language="en", recorded="2024-03-15", source="filename") -> bytes:
    names = {10: "Sarah Chen", 11: "SPEAKER_01", None: "Unknown"}
    return build_json(
        _segments(),
        lambda seg: names[seg["speaker_id"]],
        SPEAKERS,
        KEYS,
        [],
        file=ExportFile(
            uuid="0192a000-0000-7000-8000-0000000000aa",
            title="Weekly standup",
            language=language,
            duration=4350.2,
            recorded_date=recorded,
            recorded_date_source=source,
        ),
        filename="standup.mp3",
        duration=4350.2,
        redacted=False,
        summary=summary,
    ).encode("utf-8")


def read(data: bytes, hints: ParseHints | None = None):
    return get_parser("ot_json").parse(data, hints=hints or ParseHints())


def test_the_segments_survive_with_times_text_and_speaker_labels():
    doc = read(export())

    assert [(t.start, t.end, t.text) for t in doc.turns] == [
        (0.0, 4.1, "Good morning everyone."),
        (4.1, 7.0, "Morning."),
        (7.0, 9.5, "Static."),
    ]
    # Labels, not display names: the display name is the importer's Speaker.display_name.
    assert [t.speaker for t in doc.turns] == ["SPEAKER_00", "SPEAKER_01", "Unknown"]
    assert doc.timing.is_real


def test_display_names_language_date_duration_and_title_are_present_on_the_doc():
    doc = read(export())

    assert doc.declared.speaker_display_names == {"SPEAKER_00": "Sarah Chen"}
    assert doc.declared.language == "en"
    assert doc.declared.recorded_date == "2024-03-15"
    assert doc.declared.recorded_date_source == "filename"
    assert doc.declared.duration == pytest.approx(4350.2)
    assert doc.title == "Weekly standup"


def test_word_timings_survive_only_where_the_source_had_them():
    doc = read(export())

    assert doc.turns[0].words is not None
    assert [(w.word, w.start, w.end) for w in doc.turns[0].words] == [
        ("Good", 0.0, 0.4),
        ("morning", 0.5, 1.1),
    ]
    assert doc.turns[1].words is None


def test_the_summary_and_its_template_provenance_survive_without_processing_metadata():
    doc = read(export())

    assert doc.declared.summary == {"bluf": "Ship on Friday."}
    assert doc.declared.summary_template == {
        "uuid": "0192a000-0000-7000-8000-000000000001",
        "name": "Standup",
        "content_type": "standup",
        "prompt_text_sha256": "a" * 64,
    }


def test_a_document_without_a_summary_has_none():
    doc = read(export(summary=None))
    assert doc.declared.summary is None and doc.declared.summary_template is None


def test_a_malformed_date_is_dropped_not_guessed():
    assert read(export(recorded="03/15/2024")).declared.recorded_date is None


def test_a_v1_export_still_reads_and_declares_nothing():
    v1 = json.dumps(
        {
            "filename": "old.mp3",
            "duration": 12,
            "segments": [{"start_time": 0, "end_time": 2, "speaker": "Ann", "text": "Hi."}],
            "comments": [],
        }
    ).encode()

    doc = read(v1)

    assert [t.speaker for t in doc.turns] == ["Ann"]
    assert doc.declared.speaker_display_names == {}
    assert doc.declared.recorded_date is None


def test_a_time_in_the_wrong_unit_is_refused():
    document = json.loads(export())
    document["segments"][0]["end_time"] = 4_100_000.0  # milliseconds, not seconds

    with pytest.raises(TranscriptParseError, match="not an OpenTranscribe JSON"):
        read(json.dumps(document).encode())


def test_a_v2_document_missing_its_required_parts_is_refused_with_the_fixed_sentence():
    document = json.loads(export())
    del document["file"]

    with pytest.raises(TranscriptParseError, match="not an OpenTranscribe JSON"):
        read(json.dumps(document).encode())

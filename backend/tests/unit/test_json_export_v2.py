"""The JSON transcript export, ``opentranscribe.transcript`` version 2 (plan section 11.2).

Covers: the document validates against the shared model; the published JSON Schema is the one
that model generates (so what we publish is what we write); v1 fields keep their meaning; and
the two masking rules specific to JSON (word timings never carry masked text, the summary is the
viewer's).
"""

from __future__ import annotations

import json
import subprocess  # nosec B404 - runs this repo's own schema script
import sys
from pathlib import Path
from typing import Any

import pytest

from app.core.redaction_config import EffectiveRedactionConfig
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.schemas.transcript_export_v2 import TranscriptExportV2
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.opentranscribe_json import OpenTranscribeJsonParser
from app.services.transcript_import.parsers.opentranscribe_json import _ExportV1
from app.services.transcripts.transcript_export_markdown import MarkdownMeta
from app.services.transcripts.transcript_export_service import build_export_content

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]
PUBLISHED = REPO / "docs-site" / "static" / "schemas" / "opentranscribe-transcript-v2.json"

WORDS = [
    {"word": "Hello", "start": 0.0, "end": 0.4, "score": 0.9},
    {"word": "there.", "start": 0.5, "end": 0.9, "score": 0.8},
]
META = MarkdownMeta(
    title="Standup",
    recorded_date="2024-03-15",
    date_source="filename",
    duration_seconds=12.5,
    language="en",
    file_uuid="0192f3a1-0000-7000-8000-000000000001",
    redacted=False,
)
SUMMARY: dict[str, Any] = {
    "bluf": "Ship it.",
    "metadata": {
        "provider": "vllm",
        "template": {
            "uuid": "0192f3a1-0000-7000-8000-0000000000aa",
            "name": "Standup",
            "content_type": "standup",
            "prompt_text_sha256": "b" * 64,
        },
    },
}


def _export(segments=None, *, meta=META, summary=None, cfg=None, comments=None, **extra) -> dict:
    segments = segments or [
        TranscriptSegment(
            start_time=0.0, end_time=1.0, text="Hello there.", speaker_id=2, words=WORDS
        ),
        TranscriptSegment(start_time=2.0, end_time=3.0, text="No speaker.", speaker_id=None),
    ]
    text = build_export_content(
        export_format="json",
        segments=segments,
        speakers=[
            Speaker(id=7, name="SPEAKER_01"),
            Speaker(id=2, name="SPEAKER_00", display_name="Sarah Chen"),
        ],
        comments=comments or [],
        include_comments=bool(comments),
        filename="standup.wav",
        duration=12.5,
        markdown_meta=meta,
        summary=summary,
        redaction_cfg=cfg,
        **extra,
    )
    document: dict[str, Any] = json.loads(text)
    return document


def test_the_document_validates_against_the_model_and_names_its_schema() -> None:
    document = _export(summary=SUMMARY)
    parsed = TranscriptExportV2.model_validate(document)
    assert document["schema"] == "opentranscribe.transcript"
    assert document["schema_version"] == 2
    assert parsed.schema_version == 2


def test_field_presence_not_only_values() -> None:
    document = _export(summary=SUMMARY)
    assert document["file"] == {
        "uuid": "0192f3a1-0000-7000-8000-000000000001",
        "title": "Standup",
        "language": "en",
        "duration": 12.5,
        "recorded_date": "2024-03-15",
        "recorded_date_source": "filename",
    }
    assert document["speakers"] == [
        {"key": "spk_1", "label": "SPEAKER_00", "display_name": "Sarah Chen"},
        {"key": "spk_2", "label": "SPEAKER_01", "display_name": None},
    ]
    first, second = document["segments"]
    assert set(first) == {"start_time", "end_time", "speaker", "speaker_key", "text", "words"}
    assert first["speaker"] == "Sarah Chen"
    assert first["speaker_key"] == "spk_1"
    assert first["words"] == [
        {"word": "Hello", "start": 0.0, "end": 0.4},
        {"word": "there.", "start": 0.5, "end": 0.9},
    ]
    assert second["speaker_key"] is None
    assert "words" not in second
    assert document["summary"] == {
        "template": SUMMARY["metadata"]["template"],
        "data": {"bluf": "Ship it."},
    }
    assert document["comments"] == []
    assert document["redacted"] is False


def test_the_v1_fields_keep_their_meaning_and_the_v1_reader_still_reads_it() -> None:
    text = json.dumps(_export(summary=SUMMARY))
    document = json.loads(text)
    assert document["filename"] == "standup.wav"
    assert document["duration"] == 12.5
    # The v1 segment fields keep their meaning: ``speaker`` is the name shown for the speaker.
    assert [s["speaker"] for s in document["segments"]] == ["Sarah Chen", "Speaker"]
    # A reader written for v1 (it ignores what it does not know) still reads the v2 document.
    legacy = _ExportV1.model_validate_json(text)
    assert [(s.speaker, s.text) for s in legacy.segments] == [
        ("Sarah Chen", "Hello there."),
        ("Speaker", "No speaker."),
    ]
    # Our own importer reads v2 by speaker label and carries the display name beside it, so a
    # round trip keeps both.
    imported = OpenTranscribeJsonParser().parse(text.encode(), hints=ParseHints())
    assert [t.speaker for t in imported.turns] == ["SPEAKER_00", "Speaker"]
    assert imported.declared.speaker_display_names == {"SPEAKER_00": "Sarah Chen"}


def test_no_summary_means_no_summary_key() -> None:
    assert "summary" not in _export()


def test_non_ascii_is_written_as_is() -> None:
    segments = [
        TranscriptSegment(start_time=0.0, end_time=1.0, text="会议 émoji 🎉", speaker_id=None)
    ]
    text = build_export_content(
        export_format="json",
        segments=segments,
        speakers=[],
        comments=[],
        include_comments=False,
    )
    assert "会议 émoji 🎉" in text


@pytest.mark.parametrize(
    "words",
    [
        None,
        [],
        [{"word": "a", "start": 0.0}],
        [{"word": "a", "start": 0.0, "end": 0.1}, {"start": 0.2, "end": 0.3}],
        [{"word": "a", "start": "0", "end": 0.1}],
        "not a list",
    ],
)
def test_words_are_all_or_nothing(words) -> None:
    segments = [
        TranscriptSegment(start_time=0.0, end_time=1.0, text="a b", speaker_id=None, words=words)
    ]
    assert "words" not in _export(segments)["segments"][0]


def test_a_masked_segment_never_carries_the_original_words() -> None:
    cfg = EffectiveRedactionConfig(
        enabled=True, enabled_categories={"profanity"}, detectors={"wordlist"}
    )
    words = [{"word": "damn", "start": 0.0, "end": 0.4}, {"word": "it", "start": 0.5, "end": 0.7}]
    redaction = {
        "char_start": 0,
        "char_end": 4,
        "category": "profanity",
        "entity_type": "PROFANITY",
        "detector": "wordlist",
        "confidence": 1.0,
    }
    segments = [
        TranscriptSegment(
            start_time=0.0,
            end_time=1.0,
            text="damn it",
            speaker_id=None,
            words=words,
            redactions=[redaction],
        ),
        TranscriptSegment(
            start_time=1.0, end_time=2.0, text="all clean", speaker_id=None, words=words
        ),
    ]
    document = _export(segments, cfg=cfg, reveal_categories=set())
    masked, clean = document["segments"]
    assert "damn" not in json.dumps(masked)
    assert "words" not in masked
    assert clean["words"][0]["word"] == "damn"  # untouched text keeps its timings


def test_comments_are_written_with_a_null_timestamp_for_a_general_one() -> None:
    from app.models.comment import Comment
    from app.models.user import User

    general = Comment(timestamp=None, text="whole file")
    general.user = User(full_name="Ana")
    document = _export(comments=[general])
    assert document["comments"] == [{"timestamp": None, "user": "Ana", "text": "whole file"}]


# --- the published schema ----------------------------------------------------------------------


def test_the_published_schema_is_the_one_the_model_generates() -> None:
    result = subprocess.run(  # nosec B603 - fixed argv, repo script
        [
            sys.executable,
            str(REPO / "scripts" / "build" / "generate-transcript-schema.py"),
            "--check",
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_the_published_schema_declares_2020_12_and_the_required_core() -> None:
    schema = json.loads(PUBLISHED.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["properties"]["schema"]["const"] == "opentranscribe.transcript"
    assert schema["properties"]["schema_version"]["const"] == 2
    assert {"schema", "schema_version", "file", "speakers", "segments", "redacted"} <= set(
        schema["required"]
    )


def test_a_document_with_the_wrong_version_is_refused() -> None:
    document = _export()
    document["schema_version"] = 3
    with pytest.raises(ValueError, match="schema_version"):
        TranscriptExportV2.model_validate(document)

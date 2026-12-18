"""The JSON transcript export, ``opentranscribe.transcript`` version 2 (plan section 11.2).

Builds :class:`~app.schemas.transcript_export_v2.TranscriptExportV2` (the one model the
published JSON Schema is generated from and the importer reads) from already-masked data. A
pure function: no database, no session, no clock.

Two masking rules are specific to this format:

* ``words`` carry the ORIGINAL words of the recording, so a segment's timings are written only
  when its text came out of masking unchanged. A masked or withheld segment gets no ``words``
  (never a partial list), which keeps the original out of the file.
* The summary, when present, is the one the caller masked for the viewer, written without its
  top-level ``metadata`` (processing details); the template stamp that block carries becomes
  ``summary.template``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.models.speaker import Speaker
from app.schemas.transcript_export_v2 import SCHEMA_NAME
from app.schemas.transcript_export_v2 import SCHEMA_VERSION
from app.schemas.transcript_export_v2 import ExportComment
from app.schemas.transcript_export_v2 import ExportFile
from app.schemas.transcript_export_v2 import ExportSegment
from app.schemas.transcript_export_v2 import ExportSpeaker
from app.schemas.transcript_export_v2 import ExportSummary
from app.schemas.transcript_export_v2 import ExportSummaryTemplate
from app.schemas.transcript_export_v2 import ExportWord
from app.schemas.transcript_export_v2 import TranscriptExportV2
from app.services.privacy.redact_view import canonical_speaker_label_for_row
from app.services.transcripts.transcript_export_summary import template_stamp
from app.services.transcripts.transcript_export_turns import SpeakerNamer


def speaker_entries(
    speakers: list[Speaker], *, voiceprint_names: bool
) -> tuple[list[ExportSpeaker], dict[int, str]]:
    """The ``speakers`` block and a ``speaker row id -> key`` map, keys numbered by row order.

    ``display_name`` is the label a reader would see (human name, or a voiceprint's while the
    file's voiceprints are on), and ``None`` while the speaker is only its diarization label.
    """
    entries: list[ExportSpeaker] = []
    keys: dict[int, str] = {}
    for number, sp in enumerate(sorted(speakers, key=lambda s: int(s.id)), start=1):
        key = f"spk_{number}"
        shown = canonical_speaker_label_for_row(sp, voiceprint_names=voiceprint_names)
        label = str(sp.name or shown)
        entries.append(
            ExportSpeaker(key=key, label=label, display_name=shown if shown != label else None)
        )
        keys[int(sp.id)] = key
    return entries, keys


def _time(value: Any) -> float | None:
    """A non-negative number as a float; ``None`` for anything else (including booleans)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value < 0:
        return None
    return float(value)


def _words(raw: Any) -> list[ExportWord] | None:
    """The stored word timings, or ``None`` unless every word has text and both times."""
    if not isinstance(raw, list) or not raw:
        return None
    words: list[ExportWord] = []
    for item in raw:
        if not isinstance(item, Mapping):
            return None
        text, start, end = item.get("word"), _time(item.get("start")), _time(item.get("end"))
        if not isinstance(text, str) or start is None or end is None:
            return None
        words.append(ExportWord(word=text, start=start, end=end))
    return words


def _summary_block(summary: Mapping[str, Any] | None) -> ExportSummary | None:
    if not summary:
        return None
    stamp = template_stamp(summary)
    return ExportSummary(
        template=ExportSummaryTemplate(**{k: stamp.get(k) for k in _TEMPLATE_KEYS})
        if stamp
        else None,
        data={key: value for key, value in summary.items() if key != "metadata"},
    )


_TEMPLATE_KEYS = ("uuid", "name", "content_type", "prompt_text_sha256")


def build_json(
    masked: list[dict[str, Any]],
    speaker_name: SpeakerNamer,
    speakers: list[ExportSpeaker],
    speaker_keys: Mapping[int, str],
    comment_rows: list[dict[str, Any]],
    *,
    file: ExportFile,
    filename: str | None,
    duration: float | None,
    redacted: bool,
    summary: Mapping[str, Any] | None,
) -> str:
    """Segments, speakers, comments and (when given) the summary as indented UTF-8 JSON."""
    document = TranscriptExportV2(
        schema_id=SCHEMA_NAME,
        schema_version=SCHEMA_VERSION,
        filename=filename,
        duration=duration,
        file=file,
        speakers=speakers,
        segments=[
            ExportSegment(
                start_time=seg["start_time"],
                end_time=seg["end_time"],
                speaker=speaker_name(seg),
                speaker_key=speaker_keys.get(seg["speaker_id"]),
                text=seg["text"],
                words=_words(seg.get("words")),
            )
            for seg in masked
        ],
        summary=_summary_block(summary),
        comments=[
            ExportComment(timestamp=c["timestamp"], user=c["user_name"], text=c["text"])
            for c in comment_rows
        ],
        redacted=redacted,
    )
    return document.model_dump_json(
        by_alias=True, indent=2, exclude_none=False, exclude_unset=False
    )

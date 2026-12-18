"""The transcript importer: bytes in, a media-less ``MediaFile`` with segments out (#797).

Three steps, each callable alone:

* :func:`parse_import` is pure (bytes -> ``MeetingDoc``): the route runs it to refuse a bad
  file at once with the parser's fixed sentence, and the worker runs it again from the staged
  bytes.
* :func:`write_import` writes the rows through the SAME writer the eval-corpus injector uses
  (``writer``): the file is ``COMPLETED``, ``source_kind = 'import'``, its ``storage_path`` is
  the ``no-media/`` sentinel the storage seam refuses to read, and its ``completed_at`` stays
  ``NULL`` (see below). It flushes and never commits.
* :func:`downstream_tasks` says which enrichment a file with no media gets.

``completed_at`` is left ``NULL`` on purpose. The 10-minute recovery sweep selects COMPLETED
files whose ``completed_at`` is older than 30 minutes and queues whatever post-transcription
step is missing, including LLM speaker identification; an import never dispatches speaker
attributes (they read the audio), so it can never be "complete" in the sweep's sense, and a
``NULL`` keeps the sweep from re-enabling a summary the owner turned off (plan 12.4, D15).

Speakers are used verbatim (never ``normalize_speaker_label``, which hashes names away), are
``verified=False`` and are never linked to a profile by name: a match is a suggestion the user
confirms (D16). Imported text is untrusted retrieval input: data, never instructions.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from dataclasses import field
from pathlib import PurePath
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.enums import RecordedDateSource
from app.core.media_origin import IMPORTED_CONTENT_TYPE
from app.core.media_origin import SOURCE_KIND_IMPORT
from app.core.media_origin import no_media_storage_path
from app.services.files.upload_prepare_queries import add_file_to_collections
from app.services.ingest_artifacts.recorded_date_service import set_manual_date
from app.services.summaries.summary_envelope import ENVELOPE_KEYS
from app.services.summaries.summary_envelope import ENVELOPE_SCHEMA_VERSION
from app.services.summaries.summary_envelope import LEGACY_SCHEMA_VERSION
from app.services.transcript_import import ids
from app.services.transcript_import import rows as rowbuild
from app.services.transcript_import import writer
from app.services.transcript_import.model import MeetingDoc
from app.services.transcript_import.parsers.base import ParseHints
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.parsers.registry import get_parser

#: ``metadata_important`` key holding what the importer recorded about the source.
IMPORT_METADATA_KEY = "import"

#: The speakers a response lists by name; the count is always exact.
MAX_SPEAKERS_LISTED = 50

#: What an import with a summary of its own (or with summaries turned off) still runs.
_TEXT_ONLY_TASKS = ["analytics"]


class UnknownFormatError(ValueError):
    """The declared format token names no parser (the route answers 422)."""


@dataclass(frozen=True, slots=True)
class ImportRequest:
    """What the importing person chose; everything else comes from the file."""

    format: str
    filename: str
    title: str | None = None
    language: str | None = None
    recorded_date: dt.date | None = None
    speaker_prefix_names: bool = False
    run_summary: bool = True
    collection_uuid: UUID | None = None

    def to_payload(self) -> dict[str, Any]:
        """A JSON-safe dict for the Celery message."""
        return {
            "format": self.format,
            "filename": self.filename,
            "title": self.title,
            "language": self.language,
            "recorded_date": self.recorded_date.isoformat() if self.recorded_date else None,
            "speaker_prefix_names": self.speaker_prefix_names,
            "run_summary": self.run_summary,
            "collection_uuid": str(self.collection_uuid) if self.collection_uuid else None,
        }

    @classmethod
    def from_payload(cls, payload: dict[str, Any]) -> ImportRequest:
        """Rebuild what :meth:`to_payload` wrote."""
        recorded = payload.get("recorded_date")
        collection = payload.get("collection_uuid")
        return cls(
            format=payload["format"],
            filename=payload["filename"],
            title=payload.get("title"),
            language=payload.get("language"),
            recorded_date=dt.date.fromisoformat(recorded) if recorded else None,
            speaker_prefix_names=bool(payload.get("speaker_prefix_names")),
            run_summary=bool(payload.get("run_summary", True)),
            collection_uuid=UUID(collection) if collection else None,
        )


@dataclass(frozen=True, slots=True)
class ImportPreview:
    """What parsing found, shown to the person before anything is written."""

    segment_count: int
    speaker_count: int
    speakers: list[str]
    duration: float
    word_count: int
    warnings: dict[str, int] = field(default_factory=dict)
    #: Cues that share a span and text with an earlier one; written 1 ms apart.
    duplicate_cues: int = 0


@dataclass(frozen=True, slots=True)
class ImportOutcome:
    """What a write produced."""

    file_id: int
    file_uuid: str
    segment_count: int
    speaker_count: int
    duplicate_spans_nudged: int
    summary_imported: bool
    downstream_tasks: list[str] | None


def parse_import(data: bytes, request: ImportRequest, *, meeting_id: str) -> MeetingDoc:
    """Parse ``data`` as the declared format.

    Args:
        data: The uploaded bytes.
        request: The importer's choices.
        meeting_id: The file's public id; feeds the deterministic segment and speaker ids.

    Raises:
        UnknownFormatError: ``request.format`` names no parser.
        TranscriptParseError: The bytes are not that format (a fixed, user-safe sentence).
    """
    try:
        parser = get_parser(request.format)
    except KeyError as exc:
        raise UnknownFormatError(request.format) from exc
    hints = ParseHints(
        meeting_id=meeting_id,
        title=request.title,
        fallback_title=PurePath(request.filename).stem or None,
        language=request.language or "en",
        speaker_prefix_names=request.speaker_prefix_names,
    )
    return parser.parse(data, hints=hints)


def preview_of(doc: MeetingDoc) -> ImportPreview:
    """The counts the response and the dialog's result line report."""
    _rows, _turns, duplicates = rowbuild.build_segment_rows(doc, "")
    return ImportPreview(
        segment_count=len(doc.turns),
        speaker_count=len(doc.speakers),
        speakers=doc.speakers[:MAX_SPEAKERS_LISTED],
        duration=round(max(doc.duration, doc.declared.duration or 0.0), 3),
        word_count=doc.word_count,
        warnings=dict(doc.extra.get("parse_warnings", {})),
        duplicate_cues=duplicates,
    )


def downstream_tasks(doc: MeetingDoc) -> list[str] | None:
    """The ``enrich_and_dispatch`` stage list for this import (``None`` = every automatic one).

    A file that arrives with its own summary keeps it (no LLM call may replace it), and the
    exporting server's topics are not in the file, so only analytics is queued; a stage list
    skips the owner's topic opt-out, which is why it is not used otherwise.
    """
    return list(_TEXT_ONLY_TASKS) if doc.declared.summary else None


def write_import(
    db: Session,
    doc: MeetingDoc,
    *,
    file_uuid: UUID,
    user_id: int,
    organization_id: int | None,
    request: ImportRequest,
) -> ImportOutcome:
    """Write the file, its speakers and its segments. Flushes; the caller commits.

    Idempotent on ``file_uuid``: a retried task finds the row and rewrites the same content.
    """
    declared = doc.declared
    media_file, _action = writer.upsert_media_file(
        db,
        file_uuid=file_uuid,
        user_id=user_id,
        filename=request.filename,
        title=doc.title,
        language=request.language or declared.language,
        content_type=IMPORTED_CONTENT_TYPE,
        duration=max(doc.duration, declared.duration or 0.0),
        metadata_important={IMPORT_METADATA_KEY: _import_metadata(doc, request)},
        storage_path_for=lambda file_id: no_media_storage_path(user_id, file_id),
        summary_status=_summary_status(doc, request),
        source_kind=SOURCE_KIND_IMPORT,
        organization_id=organization_id,
    )
    _apply_recorded_date(media_file, doc, request)
    summary_imported = _apply_summary(media_file, doc)

    speaker_ids = writer.get_or_create_speakers(
        db,
        doc.speakers,
        media_file,
        user_id,
        lambda label: ids.speaker_uuid(doc.corpus, doc.meeting_id, "", label),
        display_names=declared.speaker_display_names,
    )
    segment_rows, _turns, nudged = rowbuild.build_segment_rows(
        doc, "", media_file_id=media_file.id, speaker_ids=speaker_ids
    )
    writer.write_segments(db, media_file.id, segment_rows)

    if request.collection_uuid is not None:
        add_file_to_collections(db, media_file.id, user_id, [request.collection_uuid])

    return ImportOutcome(
        file_id=int(media_file.id),
        file_uuid=str(media_file.uuid),
        segment_count=len(segment_rows),
        speaker_count=len(speaker_ids),
        duplicate_spans_nudged=nudged,
        summary_imported=summary_imported,
        downstream_tasks=downstream_tasks(doc),
    )


def _summary_status(doc: MeetingDoc, request: ImportRequest) -> str:
    if doc.declared.summary:
        return "completed"
    return "pending" if request.run_summary else "disabled"


def _import_metadata(doc: MeetingDoc, request: ImportRequest) -> dict[str, Any]:
    """What the file page's provenance panel reads: the format and what the parser repaired."""
    return {
        "source_format": doc.extra.get("source_format", request.format),
        "source_filename": request.filename,
        "parse_warnings": doc.extra.get("parse_warnings", {}),
        "has_word_times": any(t.words for t in doc.turns),
    }


def _apply_recorded_date(media_file: Any, doc: MeetingDoc, request: ImportRequest) -> None:
    """A date the person typed, or the file stated, is theirs: manual and locked.

    A derived date would be re-derived from the imported file's own name and opening text by the
    facts task and could be replaced by nothing; a stated one must outlive that. The source the
    exporting server held is kept in the candidate's evidence, so it is not lost.
    """
    if request.recorded_date is not None:
        chosen, evidence = request.recorded_date, "entered when the transcript was imported"
    elif doc.declared.recorded_date:
        chosen = dt.date.fromisoformat(doc.declared.recorded_date)
        source = doc.declared.recorded_date_source or RecordedDateSource.NONE.value
        evidence = f"stated by the imported OpenTranscribe export (its source was: {source})"
    else:
        return
    set_manual_date(
        media_file, dt.datetime.combine(chosen, dt.time.min, tzinfo=dt.UTC), evidence=evidence
    )


def _apply_summary(media_file: Any, doc: MeetingDoc) -> bool:
    """Store the summary an export carried, with the template stamp that made it."""
    summary = doc.declared.summary
    if not summary:
        return False
    metadata: dict[str, Any] = {"imported": True}
    if doc.declared.summary_template:
        metadata["template"] = doc.declared.summary_template
    media_file.summary_data = {**summary, "metadata": metadata}
    media_file.summary_schema_version = (
        ENVELOPE_SCHEMA_VERSION
        if all(key in summary for key in ENVELOPE_KEYS)
        else LEGACY_SCHEMA_VERSION
    )
    return True


__all__ = [
    "ImportOutcome",
    "ImportPreview",
    "ImportRequest",
    "TranscriptParseError",
    "UnknownFormatError",
    "downstream_tasks",
    "parse_import",
    "preview_of",
    "write_import",
]

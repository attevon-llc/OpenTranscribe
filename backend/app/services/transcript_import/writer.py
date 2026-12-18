"""Row writers for a transcript that has no media: ``MediaFile``, ``Speaker``, segments.

Shared by the eval-corpus injector (``app.scripts.corpus_injection.injector``) and the
transcript importer. They create the same rows the transcription pipeline creates, so the
production search-indexing task, the read gates and the retention jobs treat them as any
other completed file. Why that is safe, verified against the code rather than assumed:

* **Nothing fires on insert.** The only SQLAlchemy event listeners in the backend are
  engine-level query timers (``core/db_metrics.py``), and there is no ``CREATE TRIGGER`` /
  ``NOTIFY`` anywhere in ``alembic/versions/``.
* **Every ASR dispatch goes through ``tasks/transcription/dispatch.py``**, and every
  *automated* caller of it selects on ``PROCESSING``, ``PENDING``, ``DOWNLOADING`` or
  ``ERROR``. Rows are written ``COMPLETED``, which no beat job turns back into ASR.
  ``PROCESSING`` is the dangerous one (startup recovery **deletes** a file's segments and
  re-queues ASR) and ``PENDING`` is hard-deleted by ``orphan_upload_sweeper`` 30 minutes
  after ``upload_time``: never leave a row in either.
* ``completed_at`` is written ``NULL``. The 10-minute health check's "incomplete
  post-transcription" sweep selects ``COMPLETED AND completed_at < now-30min`` and would
  otherwise queue summarization, topic extraction and LLM speaker-ID against a row whose
  owner never asked for them. ``NULL < cutoff`` is never true, so the row stays inert, and
  retention cleanup falls back to ``upload_time``. A caller that has dispatched everything
  the sweep looks for sets it afterwards.
* **No object is written to storage and none is needed.** ``storage_path`` is ``NOT NULL``
  but nothing validates that the key resolves, and neither the search-indexing path nor the
  chat/RAG retrieval path reads object storage at all, both are pure Postgres + OpenSearch.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from collections.abc import Sequence
from datetime import UTC
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete
from sqlalchemy import insert
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment
from app.services.ingest_artifacts.date_sources import from_filename
from app.services.ingest_artifacts.recorded_date import DateCandidate
from app.services.ingest_artifacts.recorded_date import resolve as resolve_recorded_date
from app.services.ingest_artifacts.recorded_date_service import apply_resolution
from app.utils.speaker_identity_detail import ORIGIN_CREATED
from app.utils.speaker_identity_source import record_human_identity


def refresh_recorded_date(
    media_file: MediaFile, candidates: Sequence[DateCandidate | None] = ()
) -> None:
    """Resolve this row's recording date through the SAME resolver a real upload uses.

    ``candidates`` are the writer's own observations (the corpus record, or the date the
    importer was given); the filename is consulted too. All of them go through
    ``services/ingest_artifacts.resolve``, so no writer picks a winner of its own and the
    precedence rule stays in one place. The date therefore never lands without provenance
    (``ck_media_file_recorded_date_provenance``).
    """
    apply_resolution(
        media_file,
        resolve_recorded_date([*candidates, from_filename(media_file.filename)]),
    )


def upsert_media_file(
    db: Session,
    *,
    file_uuid: UUID,
    user_id: int,
    filename: str,
    title: str,
    language: str | None,
    content_type: str,
    duration: float,
    metadata_important: dict[str, Any],
    storage_path_for: Callable[[int], str],
    date_candidates: Sequence[DateCandidate | None] = (),
    summary_status: str = "not_configured",
    source_kind: str | None = None,
    organization_id: int | None = None,
) -> tuple[MediaFile, str]:
    """Create or refresh the ``MediaFile`` for one media-less transcript.

    Idempotent on ``file_uuid``: a second call finds the same row and updates it.

    Args:
        db: Session to write through; flushed, not committed.
        file_uuid: Public identity of the row.
        user_id: Owner.
        filename: Display filename; also a recorded-date source.
        title: Display title.
        language: ISO language code, ``None`` when nobody declared one.
        content_type: A deliberately non-``audio/*``/``video/*`` type: the row has no media
            and a MIME type claiming otherwise invites a player to try.
        duration: Seconds.
        metadata_important: Stored verbatim on the row.
        storage_path_for: Builds the storage key from the integer PK, which is only known
            after the first flush (as ``upload.py`` does).
        date_candidates: The writer's own recorded-date observations.
        summary_status: Initial ``summary_status``.
        source_kind: ``media_file.source_kind`` (``import`` for the importer, ``None`` for the
            eval injector, whose rows predate the column).
        organization_id: The tenant a NEW row belongs to (``None`` = personal scope); an
            existing row keeps its own.

    Returns:
        ``(media_file, "created" | "updated")``.
    """
    existing = db.execute(select(MediaFile).where(MediaFile.uuid == file_uuid)).scalar_one_or_none()
    action = "updated" if existing else "created"

    media_file = existing or MediaFile(
        uuid=file_uuid, user_id=user_id, organization_id=organization_id
    )
    media_file.filename = filename
    media_file.title = title
    media_file.language = language
    media_file.content_type = content_type
    media_file.file_size = 0
    media_file.duration = round(duration, 3)
    media_file.status = FileStatus.COMPLETED
    media_file.completed_at = None  # see the module docstring
    media_file.upload_time = datetime.now(UTC)
    media_file.is_public = False
    media_file.source_kind = source_kind
    media_file.summary_status = summary_status
    media_file.metadata_important = metadata_important
    media_file.storage_path = media_file.storage_path or "pending"

    refresh_recorded_date(media_file, date_candidates)

    if existing is None:
        db.add(media_file)
    db.flush()  # the integer PK is needed to build the storage key
    media_file.storage_path = storage_path_for(media_file.id)
    db.flush()
    return media_file, action


def get_or_create_speakers(
    db: Session,
    labels: Iterable[str],
    media_file: MediaFile,
    user_id: int,
    uuid_for: Callable[[str], UUID],
    display_names: Mapping[str, str] | None = None,
) -> dict[str, int]:
    """One ``Speaker`` per distinct label, keyed the way production keys them.

    The live DDL carries ``UNIQUE(user_id, media_file_id, name)`` (which the ORM class does
    not declare), so this is get-or-create rather than delete-and-insert; deleting would
    also drop any profile links a previous run established. Speakers are written
    ``verified=False`` and never linked to a profile here.

    Args:
        db: Session to write through.
        labels: Distinct speaker labels, used verbatim (never normalized: that hashes names
            away).
        media_file: The file the speakers belong to.
        user_id: Owner.
        uuid_for: Deterministic public id for a label.
        display_names: Label -> the name to show for it, for a source that states one (an
            OpenTranscribe export). A name already set on an existing speaker is kept.

    Returns:
        Label -> ``speaker.id``.
    """
    mapping: dict[str, int] = {}
    for label in labels:
        speaker = db.execute(
            select(Speaker).where(
                Speaker.user_id == user_id,
                Speaker.media_file_id == media_file.id,
                Speaker.name == label,
            )
        ).scalar_one_or_none()
        if speaker is None:
            speaker = Speaker(
                uuid=uuid_for(label),
                user_id=user_id,
                media_file_id=media_file.id,
                name=label,
                verified=False,
            )
            stated = (display_names or {}).get(label)
            if stated:
                # The importing person states this name: record it like every typed name.
                speaker.display_name = stated
                record_human_identity(speaker, user_id=user_id, origin=ORIGIN_CREATED)
            db.add(speaker)
            db.flush()
        mapping[label] = speaker.id
    return mapping


def write_segments(db: Session, media_file_id: int, segment_rows: list[dict[str, Any]]) -> None:
    """Replace a file's segments (delete, then bulk insert: ``tasks/transcription/storage.py``)."""
    db.execute(delete(TranscriptSegment).where(TranscriptSegment.media_file_id == media_file_id))
    if segment_rows:
        db.execute(insert(TranscriptSegment), segment_rows)
    db.flush()

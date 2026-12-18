"""Celery task: import one staged transcript (``imports.ingest_transcript``, CPU queue).

The route has validated the file and staged its bytes (``transcript_import.staging``); this task
parses them again, writes the rows in ONE transaction, then hands the new file to the same
enrichment fan-out a transcription ends with, with ``media=False`` (search indexing, file facts,
redaction detection, analytics, and the summary and topics the owner has switched on; never
speaker attributes or clustering, which read audio). It loads no model and holds no GPU.

The write is idempotent on the file's uuid, so Celery's retry of a dropped connection rewrites
the same rows. A transcript whose staged bytes expired, or that no longer parses, is reported to
the owner and logged, never retried: nothing a retry could change.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from sqlalchemy.exc import OperationalError

from app.core.celery import celery_app
from app.db.session_utils import session_scope
from app.services.transcript_import import staging
from app.services.transcript_import.parsers.base import TranscriptParseError
from app.services.transcript_import.service import ImportOutcome
from app.services.transcript_import.service import ImportRequest
from app.services.transcript_import.service import UnknownFormatError
from app.services.transcript_import.service import parse_import
from app.services.transcript_import.service import write_import
from app.utils.websocket_notify import send_ws_event

logger = logging.getLogger(__name__)

#: A WebSocket event type for an import that could not finish (the SPA shows its message).
IMPORT_FAILED_EVENT = "transcript_import_failed"

_EXPIRED = "The uploaded transcript expired before it could be imported. Please import it again."
_UNREADABLE = "The transcript could not be imported."


@celery_app.task(
    name="imports.ingest_transcript",
    max_retries=2,
    autoretry_for=(ConnectionError, TimeoutError, OperationalError),
    retry_backoff=True,
    ignore_result=True,
)
def ingest_transcript_task(
    import_uuid: str,
    file_uuid: str,
    user_id: int,
    organization_id: int | None,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Import the transcript staged under ``import_uuid`` as the file ``file_uuid``.

    Args:
        import_uuid: The import's public id (the staging key).
        file_uuid: The new file's public id, chosen by the route.
        user_id: The owner.
        organization_id: The tenant the file belongs to, ``None`` for personal scope.
        request: ``ImportRequest.to_payload()``.

    Returns:
        ``{"status": "imported" | "failed", ...}``; ``failed`` carries a ``reason``.
    """
    spec = ImportRequest.from_payload(request)
    data = staging.read(import_uuid)
    if data is None:
        return _fail(import_uuid, user_id, spec, "expired", _EXPIRED)
    try:
        doc = parse_import(data, spec, meeting_id=file_uuid)
        with session_scope() as db:
            outcome = write_import(
                db,
                doc,
                file_uuid=UUID(file_uuid),
                user_id=user_id,
                organization_id=organization_id,
                request=spec,
            )
    except (TranscriptParseError, UnknownFormatError):
        # The route parsed the same bytes before staging them; reaching here is a changed
        # parser between request and worker. The message is fixed: it never echoes content.
        logger.warning("Staged transcript %s no longer parses", import_uuid, exc_info=True)
        return _fail(import_uuid, user_id, spec, "unparseable", _UNREADABLE)

    _after_commit(outcome, user_id)
    staging.discard(import_uuid)
    logger.info(
        "Imported transcript %s as file %s: %d segments, %d speakers",
        import_uuid,
        file_uuid,
        outcome.segment_count,
        outcome.speaker_count,
    )
    return {"status": "imported", "file_uuid": file_uuid, "segments": outcome.segment_count}


def _after_commit(outcome: ImportOutcome, user_id: int) -> None:
    """Announce the file and start its enrichment; the rows are committed and readable."""
    from app.models.media import MediaFile
    from app.services.notifications.file_created_event import notify_file_created
    from app.tasks.transcription.enrich import enrich_and_dispatch

    enrich_and_dispatch.delay(
        outcome.file_id,
        outcome.file_uuid,
        user_id,
        downstream_tasks=outcome.downstream_tasks,
        media=False,
    )
    with session_scope() as db:
        media_file = db.query(MediaFile).filter(MediaFile.id == outcome.file_id).one()
        notify_file_created(user_id, media_file)


def _fail(
    import_uuid: str, user_id: int, spec: ImportRequest, reason: str, message: str
) -> dict[str, Any]:
    staging.discard(import_uuid)
    send_ws_event(
        user_id,
        IMPORT_FAILED_EVENT,
        {"import_id": import_uuid, "filename": spec.filename, "message": message},
    )
    return {"status": "failed", "reason": reason}

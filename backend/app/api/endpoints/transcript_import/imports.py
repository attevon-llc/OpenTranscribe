"""Transcript import: bring in a transcript that did not come from our speech recognition (#797).

``POST /api/imports/transcript`` takes one SRT, WebVTT, SBV or OpenTranscribe JSON file, refuses
it at once when it cannot be read, and queues the import (202). The new file has no media: it is
searchable, summarisable and chat-able like any transcript, and has no player, waveform,
download or re-transcription. ``GET /api/imports/formats`` is the one description of what is
accepted, so the import dialog keeps no list of its own.

Handlers only adapt: the file is bounded here, everything else is in
``services/transcript_import``. The upload ceiling is ``TRANSCRIPT_IMPORT_MAX_BYTES``, enforced
while the body streams (``middleware/upload_limit.py``) and again here on the bytes read.
"""

from __future__ import annotations

import datetime as dt
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import Form
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import status
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.api.deps_context import RequestContext
from app.api.deps_context import get_current_context
from app.api.rate_limit import get_directory_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.core.config import settings
from app.db.base import get_db
from app.legal.processing_gate import require_processing_allowed
from app.schemas.transcript_import import TranscriptFormat
from app.schemas.transcript_import import TranscriptFormatsResponse
from app.schemas.transcript_import import TranscriptImportAccepted
from app.services.transcript_import.parsers.registry import supported_formats
from app.services.transcript_import.reasons import ImportReason
from app.services.transcript_import.reasons import refusal
from app.services.transcript_import.service import ImportRequest
from app.services.transcript_import.submit import submit_import
from app.tasks.transcript_import.transcript_import_task import ingest_transcript_task
from app.utils.filename import sanitize_filename

router = APIRouter()


@router.get("/formats", response_model=TranscriptFormatsResponse)
def get_transcript_formats(
    ctx: RequestContext = Depends(get_current_context),
) -> TranscriptFormatsResponse:
    """The accepted transcript formats and the size limit, for the import dialog."""
    return TranscriptFormatsResponse(
        formats=[
            TranscriptFormat(
                token=f.token,
                label=f.label,
                extensions=list(f.extensions),
                speaker_source=f.speaker_source,
                carries_metadata=f.carries_metadata,
            )
            for f in supported_formats()
        ],
        max_bytes=settings.TRANSCRIPT_IMPORT_MAX_BYTES,
    )


@router.post(
    "/transcript",
    response_model=TranscriptImportAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        413: {"description": "The file is larger than the transcript size limit."},
        422: {
            "description": "Unknown format or language, an empty file, or a file that is not "
            "valid for its format."
        },
        503: {"description": "The import could not be queued; nothing was stored."},
    },
)
@limiter.shared_limit(
    get_directory_rate_limit(), scope="transcript-import", key_func=user_or_ip_key
)
async def import_transcript(
    request: Request,
    response: Response,
    file: UploadFile = File(..., description="The transcript file."),
    format_token: str = Form(
        ..., alias="format", description="One of the tokens from GET /imports/formats."
    ),
    title: str | None = Form(None, max_length=255),
    language: str | None = Form(None, max_length=8),
    recorded_date: dt.date | None = Form(None, description="The recording's date, YYYY-MM-DD."),
    speaker_prefix_names: bool = Form(
        False, description="Read 'Name:' at the start of a line as the speaker (SRT, SBV)."
    ),
    run_summary: bool = Form(True, description="Generate an AI summary when one is configured."),
    collection_uuid: UUID | None = Form(None),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> TranscriptImportAccepted:
    """Import one transcript file as a library file with no media (202)."""
    ceiling = settings.TRANSCRIPT_IMPORT_MAX_BYTES
    data = await file.read(ceiling + 1)
    if len(data) > ceiling:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            {
                "reason_code": ImportReason.TOO_LARGE.value,
                "message": f"The transcript file is larger than the {ceiling // (1024 * 1024)} MB limit.",
            },
        )
    if not data.strip():
        raise refusal(ImportReason.EMPTY_FILE)

    user_id, organization_id = int(ctx.user.id), ctx.org_id
    # The legal processing gate, before anything is parsed or staged: the file's owner will be
    # the importing user, in the request's tenant (as prepare_upload does).
    await run_in_threadpool(
        lambda: require_processing_allowed(
            db, owner_user_id=user_id, organization_id=organization_id
        )
    )
    submitted = await run_in_threadpool(
        submit_import,
        data=data,
        request=ImportRequest(
            format=format_token,
            filename=sanitize_filename(file.filename or "transcript"),
            title=(title or "").strip() or None,
            language=(language or "").strip().lower() or None,
            recorded_date=recorded_date,
            speaker_prefix_names=speaker_prefix_names,
            run_summary=run_summary,
            collection_uuid=collection_uuid,
        ),
        user_id=user_id,
        organization_id=organization_id,
        enqueue=ingest_transcript_task.delay,
    )
    preview = submitted.preview
    return TranscriptImportAccepted(
        import_uuid=str(submitted.import_uuid),
        file_uuid=str(submitted.file_uuid),
        segment_count=preview.segment_count,
        speaker_count=preview.speaker_count,
        speakers=preview.speakers,
        duration_seconds=preview.duration,
        word_count=preview.word_count,
        warnings=preview.warnings,
        duplicate_cues=preview.duplicate_cues,
    )

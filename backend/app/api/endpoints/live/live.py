"""Live transcription sessions: start, re-issue a token, read, list engines (issue #69).

The browser sends audio straight to the engine with the token minted here; these routes never
carry audio, except ``POST /live/sessions/{uuid}/recover``, which takes the browser's own backup
recording of a session the engine could not finish.

Routes declare no service-token scope, so a service token gets 403 on every one of them (routes
are closed to service tokens by default; ``auth/notes/service-tokens.md``).
"""

from __future__ import annotations

from typing import NoReturn
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import File
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import UploadFile
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import RequestContext
from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.hold_refusal import refuse_reprocess_if_held
from app.api.rate_limit import get_auth_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.db.base import get_db
from app.legal.processing_gate import require_processing_allowed
from app.schemas.live import LiveEngineInfo
from app.schemas.live import LiveSessionCreate
from app.schemas.live import LiveSessionCreated
from app.schemas.live import LiveSessionStatus
from app.schemas.live import LiveTokenResponse
from app.services.live import engine_catalog
from app.services.live import recovery
from app.services.live import session_queries
from app.services.live import sessions as service
from app.services.live.errors import LiveSessionError
from app.services.live.errors import SessionNotFoundError
from app.tasks.live.live_handoff import PORTS

router = APIRouter()


def _pass_gates(db: Session, ctx: RequestContext) -> None:
    """Gates 1 and 2 of the plan's order: ``live.enabled``, then the legal processing gate."""
    try:
        service.require_enabled(db)
    except LiveSessionError as error:
        _refuse(error)
    require_processing_allowed(db, owner_user_id=int(ctx.user.id), organization_id=ctx.org_id)


def _refuse(error: LiveSessionError) -> NoReturn:
    headers = {"Retry-After": str(error.retry_after_s)} if error.retry_after_s is not None else None
    raise HTTPException(
        status_code=error.status_code,
        detail={"code": error.code, "message": str(error)},
        headers=headers,
    )


@router.post("/sessions", response_model=LiveSessionCreated, status_code=status.HTTP_201_CREATED)
@limiter.limit(get_auth_rate_limit(), key_func=user_or_ip_key)
def create_session(
    request: Request,
    body: LiveSessionCreate,
    response: Response,  # required by slowapi
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _grant: RequestContext = Depends(refuse_under_support_grant),
) -> LiveSessionCreated:
    """Start a live session and return the token and address of the engine's socket."""
    _pass_gates(db, ctx)
    try:
        created = service.create_session(db, ctx.user, ctx.org_id, body)
    except LiveSessionError as error:
        _refuse(error)
    db.commit()
    return created


@router.post("/sessions/{session_uuid}/token", response_model=LiveTokenResponse)
@limiter.shared_limit(get_auth_rate_limit(), scope="live-token", key_func=user_or_ip_key)
def reissue_token(
    request: Request,
    session_uuid: UUID,
    response: Response,  # required by slowapi
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _grant: RequestContext = Depends(refuse_under_support_grant),
) -> LiveTokenResponse:
    """A fresh token for a session that has not opened yet."""
    _pass_gates(db, ctx)
    try:
        return service.remint_token(db, ctx.user, str(session_uuid))
    except LiveSessionError as error:
        _refuse(error)


@router.get("/sessions/{session_uuid}", response_model=LiveSessionStatus)
def get_session(
    session_uuid: UUID,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> LiveSessionStatus:
    """Where the caller's session stands."""
    found = session_queries.get_status_row(db, int(ctx.user.id), session_uuid)
    if found is None:
        _refuse(SessionNotFoundError("Live session not found."))
    row, file_uuid, duration = found
    return LiveSessionStatus.model_validate(
        {
            "state": row.state,
            "end_reason": row.end_reason,
            "file_uuid": file_uuid,
            "duration_s": duration,
        }
    )


@router.get("/engines", response_model=list[LiveEngineInfo])
def list_engines(
    ctx: RequestContext = Depends(get_current_context),
) -> list[LiveEngineInfo]:
    """The engine selector's catalog: what is installed, how fast, how many slots are free."""
    return engine_catalog.list_engines()


def _store_backup(db: Session, ctx: RequestContext, session_uuid: UUID, file: UploadFile) -> None:
    """Validate the backup, put it in object storage, then end the session with it."""
    from app.api.endpoints.files.upload import upload_file_to_storage
    from app.api.endpoints.files.upload import validate_file_size_for_tenant
    from app.api.endpoints.files.upload import validate_file_type
    from app.core.config import settings
    from app.services.storage.object_controls import remove_object_reported
    from app.utils.file_validation import HEADER_READ_SIZE
    from app.utils.file_validation import validate_uploaded_file
    from app.utils.media_types import normalize_media_content_type

    try:
        target = recovery.prepare(
            db, int(ctx.user.id), str(session_uuid), file.filename or "live.webm"
        )
    except LiveSessionError as error:
        _refuse(error)
    # Recovery replaces the file's recording and transcript, so a hold refuses it (freeze plan 3.1).
    refuse_reprocess_if_held(db, target.file_id, actor=ctx.user, action="recover")
    validate_file_type(file)
    content_type = normalize_media_content_type(file.content_type) or "application/octet-stream"
    spool = file.file
    head = spool.read(HEADER_READ_SIZE)
    valid, detail = validate_uploaded_file(head, content_type, file.filename)
    if not valid:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=detail)
    spool.seek(0, 2)
    size = spool.tell()
    validate_file_size_for_tenant(size, ctx.org_id)
    upload_file_to_storage(spool, size, target.storage_path, content_type)
    try:
        recovery.finish(
            db,
            int(ctx.user.id),
            str(session_uuid),
            recovery.StoredBackup(target.storage_path, size, content_type),
            PORTS,
        )
    except LiveSessionError as error:
        remove_object_reported(settings.MEDIA_BUCKET_NAME, target.storage_path)
        _refuse(error)


@router.post("/sessions/{session_uuid}/recover", response_model=LiveSessionStatus)
@limiter.shared_limit(get_auth_rate_limit(), scope="live-recover", key_func=user_or_ip_key)
def recover_session(
    request: Request,
    session_uuid: UUID,
    response: Response,  # required by slowapi
    file: UploadFile = File(...),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
    _grant: RequestContext = Depends(refuse_under_support_grant),
) -> LiveSessionStatus:
    """End a session the engine could not finish, with the browser's backup recording.

    The backup is stored as the file's recording, the engine's archive is discarded, and the
    batch pass starts. It may also replace the engine's own recording of an ended session when
    that recording is incomplete (holes, or an assembly that failed). 404 for a session that is
    not the caller's, 409 when it has nothing to recover (not opened yet), already has a complete
    recording, or its file is still being processed.
    """
    _pass_gates(db, ctx)
    _store_backup(db, ctx, session_uuid, file)
    return get_session(session_uuid, db, ctx)

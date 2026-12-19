"""Playback routes: open a session, and the proxy that serves its playlist, init and segments.

``POST /{file_uuid}/playback-session`` is the player asking how to play a file (the server's own
route, or HLS because the client cannot play the original). The three ``GET`` routes below are the
HLS URLs it hands back. The engine stays on the internal network: the backend authorises every
request (signed path token, then one indexed SELECT against the file's row), forwards it, and
streams the answer back without buffering a segment whole (the media playback design notes). A token minted for a stored pre-render (``source = stored``) is answered from object
storage instead, after the same checks (``pre_render_storage.open_part``).

Every failure that could reveal whether a file exists (a bad or expired token, a revoked or deleted
file, a segment out of range, an engine 404) answers the same ``404 {"detail": "Not found"}``. The
only differing answers are ``503`` with ``Retry-After`` for an engine that is busy or preparing,
which the player retries.
"""

from __future__ import annotations

import logging
import re

import httpx
from fastapi import APIRouter
from fastapi import Depends
from fastapi import Header
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from fastapi.responses import JSONResponse
from fastapi.responses import Response
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app.api.deps_context import get_current_context
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.files.media_less_guard import require_media
from app.api.masked_media_delivery import OfferKind
from app.api.masked_media_delivery import masked_media_offer
from app.api.response_docs import body_response
from app.auth.audit_events import AuditEventType
from app.core.config import settings
from app.core.exceptions import StorageError
from app.db.base import get_db
from app.engine_client import playback as engine_playback
from app.models.user import User
from app.schemas.playback import PlaybackSessionRequest
from app.schemas.playback import PlaybackSessionResponse
from app.services.access.request_context import RequestContext
from app.services.audit.content_audit import KIND_PLAYBACK_SESSION
from app.services.audit.content_audit import record_file_event
from app.services.playback import pre_render_storage
from app.services.playback import session_service
from app.services.playback import tokens
from app.services.playback.delivery import PlaybackReason
from app.services.playback.delivery import resolve_delivery
from app.utils.uuid_parse import parse_uuid_or_none

from .crud import get_media_file_by_uuid

router = APIRouter()
logger = logging.getLogger(__name__)

RETRY_AFTER_SECONDS = "2"
#: Only these upstream headers reach the browser. Everything else is the engine's business.
_PASSED_HEADERS = ("content-type", "content-length", "content-range", "accept-ranges")
_RANGE = re.compile(r"^bytes=\d*-\d*$")
_BUSY_DETAIL = {"code": "playback_busy", "message": "Playback is busy; retry shortly."}
#: A reader whose redaction policy masks the audio plays the masked copy from ``/stream-url``; a
#: session would stream the unmasked original.
_MASKED_DETAIL = {
    "code": "audio_masked",
    "message": "The audio of this file is masked for you; play it from its stream URL.",
}


def _not_found() -> JSONResponse:
    return JSONResponse({"detail": "Not found"}, status_code=status.HTTP_404_NOT_FOUND)


def _retry(code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {"detail": {"code": code, "message": message}},
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        headers={"Retry-After": RETRY_AFTER_SECONDS},
    )


@router.post(
    "/{file_uuid}/playback-session",
    response_model=PlaybackSessionResponse,
    responses={
        409: {"description": "The reader's policy masks the audio (code audio_masked)."},
        503: {"description": "The engine is at its session limit (code playback_busy)."},
    },
)
def open_playback_session(
    file_uuid: str,
    payload: PlaybackSessionRequest,
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> PlaybackSessionResponse:
    """Open how a file plays: HLS when the original cannot play, the original otherwise."""
    db_file = get_media_file_by_uuid(
        db, file_uuid, current_user.id, bypass=ctx.bypass, organization_id=ctx.org_id
    )
    require_media(db_file)
    if not db_file.storage_path:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Video not found for this file")
    # The audio mask is decided before playback delivery, as /stream-url and the speaker preview
    # do: an HLS session of the original would carry the audio the policy masks.
    offer = masked_media_offer(
        db,
        db_file,
        current_user,
        organization_id=ctx.org_id,
        under_grant=ctx.bypass.under_grant,
        admin_reveal_allowed=ctx.bypass.admin_reveal_allowed,
        reveal_requested=False,
        for_download=False,
    )
    if offer.kind is not OfferKind.ORIGINAL:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=_MASKED_DETAIL)
    record_file_event(
        db,
        request,
        event=AuditEventType.CONTENT_MEDIA_ACCESS,
        actor=current_user,
        file=db_file,
        details={"kind": KIND_PLAYBACK_SESSION, "reason": payload.reason},
        bypass=ctx.bypass,
    )
    try:
        delivery = resolve_delivery(
            db,
            db_file,
            viewer_id=int(current_user.id),
            ttl_seconds=ctx.bypass.presign_ttl(settings.MEDIA_URL_EXPIRE_SECONDS),
            reason=PlaybackReason(payload.reason),
        )
    except engine_playback.PlaybackBusyError:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=_BUSY_DETAIL,
            headers={"Retry-After": RETRY_AFTER_SECONDS},
        ) from None
    return PlaybackSessionResponse(**delivery.as_dict())


async def _proxy(
    file_uuid: str, raw_token: str, path: str, segment: int | None, range_header: str | None
) -> Response:
    token = tokens.verify(raw_token)
    canonical = parse_uuid_or_none(file_uuid)
    if token is None or canonical is None or token.file_uuid != str(canonical):
        return _not_found()
    if segment is not None and not 0 <= segment < token.segment_count:
        return _not_found()
    storage_path = await run_in_threadpool(session_service.authorize, token)
    if storage_path is None:
        return _not_found()
    range_value = range_header if range_header and _RANGE.match(range_header) else None
    if token.source == tokens.SOURCE_STORED:
        return await _stored(storage_path, path, range_value)
    try:
        upstream = await engine_playback.open_stream(token.session_id, path, range_value)
        if upstream.status_code == status.HTTP_404_NOT_FOUND:
            # The engine restarted and forgot the session: register it again once from the token.
            await upstream.aclose()
            await run_in_threadpool(session_service.reregister, token, storage_path)
            upstream = await engine_playback.open_stream(token.session_id, path, range_value)
    except engine_playback.PlaybackBusyError:
        return _retry("playback_busy", "Playback is busy; retry shortly.")
    except engine_playback.PlaybackUnavailableError:
        logger.warning("Engine playback unavailable while serving %s", path, exc_info=True)
        return _retry("playback_unavailable", "Playback is not available right now.")
    return await _relay(upstream)


async def _stored(storage_path: str, path: str, range_value: str | None) -> Response:
    """Serve one object of the file's stored pre-render from object storage.

    A render retired since the token was minted is the uniform 404 (the player asks for a new
    session); a storage outage is a 503 the player retries. The body is a sync iterator, which
    Starlette's ``StreamingResponse`` reads in its threadpool.
    """
    try:
        part = await run_in_threadpool(
            pre_render_storage.open_part, storage_path, path, range_value
        )
    except StorageError:
        logger.warning("Object storage unavailable while serving %s", path, exc_info=True)
        return _retry("playback_unavailable", "Playback is not available right now.")
    if part is None:
        return _not_found()
    headers = {**part.headers, "Cache-Control": "private, max-age=3600"}
    return StreamingResponse(part.chunks, status_code=part.status_code, headers=headers)


async def _relay(upstream: httpx.Response) -> Response:
    code = upstream.status_code
    if code == status.HTTP_404_NOT_FOUND:
        await upstream.aclose()
        return _not_found()
    if code == status.HTTP_503_SERVICE_UNAVAILABLE:
        await upstream.aclose()
        return _retry("playback_preparing", "Playback is being prepared; retry shortly.")
    if code not in (status.HTTP_200_OK, status.HTTP_206_PARTIAL_CONTENT):
        await upstream.aclose()
        logger.warning("Engine playback answered %s", code)
        return _retry("playback_unavailable", "Playback is not available right now.")
    headers = {name: upstream.headers[name] for name in _PASSED_HEADERS if name in upstream.headers}
    headers["Cache-Control"] = "private, max-age=3600"
    return StreamingResponse(
        upstream.aiter_raw(),
        status_code=code,
        headers=headers,
        background=BackgroundTask(upstream.aclose),
    )


@router.post("/{file_uuid}/hls/{token}/release", status_code=status.HTTP_204_NO_CONTENT)
async def hls_release(file_uuid: str, token: str) -> Response:
    """End the session now: the page is leaving, so its engine slot is free for the next viewer.

    The signed token is the credential, as on the playlist and segment routes above (the browser's
    ``sendBeacon`` and a ``keepalive`` fetch cannot carry an ``Authorization`` header); it names the
    session, the file and its owner, and ends only that session. No database read is needed: a
    session of a file since deleted or re-owned is ended all the more. A bad or expired token, or
    one for another file, is the uniform 404. An engine that is unreachable already forgot the
    session, so the answer is 204 regardless. A stored pre-render holds no engine session.
    """
    parsed = tokens.verify(token)
    canonical = parse_uuid_or_none(file_uuid)
    if parsed is None or canonical is None or parsed.file_uuid != str(canonical):
        return _not_found()
    if parsed.source == tokens.SOURCE_ENGINE:
        await run_in_threadpool(engine_playback.close_session, parsed.session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{file_uuid}/hls/{token}/main.m3u8",
    response_class=Response,
    responses=body_response("The VOD playlist.", "application/vnd.apple.mpegurl"),
)
async def hls_playlist(
    file_uuid: str, token: str, range_header: str | None = Header(default=None, alias="Range")
) -> Response:
    """The session's VOD playlist (the engine answers once it is ready)."""
    return await _proxy(file_uuid, token, "main.m3u8", None, range_header)


@router.get(
    "/{file_uuid}/hls/{token}/init.mp4",
    response_class=Response,
    responses=body_response("The fMP4 initialisation segment.", "video/mp4"),
)
async def hls_init(
    file_uuid: str, token: str, range_header: str | None = Header(default=None, alias="Range")
) -> Response:
    """The rendition's fMP4 initialisation segment."""
    return await _proxy(file_uuid, token, "init.mp4", None, range_header)


@router.get(
    "/{file_uuid}/hls/{token}/seg/{number}.m4s",
    response_class=Response,
    responses=body_response("One media segment.", "video/iso.segment"),
)
async def hls_segment(
    file_uuid: str,
    token: str,
    number: str,
    range_header: str | None = Header(default=None, alias="Range"),
) -> Response:
    """One media segment; ``Range`` is passed through."""
    if not number.isascii() or not number.isdigit() or len(number) > 7:
        return _not_found()
    return await _proxy(file_uuid, token, f"seg/{int(number)}.m4s", int(number), range_header)

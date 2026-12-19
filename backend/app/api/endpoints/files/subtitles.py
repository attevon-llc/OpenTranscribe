"""API endpoints for subtitle generation.

**An export is a transcript read surface, and it is gated like one.**
``SubtitleService`` masks with the segment's *cached* spans, so on a file whose
detection scan never ran, is queued, or is mid-flight there is nothing to apply
and the export writes the raw transcript to disk — with nothing in the resulting
file to say the scan was incomplete. :func:`_redaction_pending` (the same helper
``GET /files/{uuid}`` and ``GET /files/{uuid}/segments`` use) decides that here
too, so the download cannot be a way around the gate the page already applies.
"""

import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter
from fastapi import Body
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth import get_current_active_user
from app.api.response_docs import event_stream_response
from app.auth.audit_events import AuditEventType
from app.core.exceptions import DomainError
from app.db.base import get_db
from app.models.user import User
from app.services.access.request_context import RequestContext
from app.services.access.uuid_helpers import get_file_by_uuid_with_permission
from app.services.audit.content_audit import AuditedResource
from app.services.audit.content_audit import record_content_event
from app.services.files.download_events import DOCUMENT_EXPORT_ERRORS
from app.utils.download_names import download_base_name

router = APIRouter()
logger = logging.getLogger(__name__)


def _bulk_job_signature(user_id: int | None, nonce: str) -> str:
    """HMAC binding a bulk-export job id to the user who prepared it."""
    import hashlib
    import hmac

    from app.core.config import settings

    message = f"opentranscribe/bulk-export/v1:{user_id}:{nonce}".encode()
    return hmac.new(settings.JWT_SECRET_KEY.encode(), message, hashlib.sha256).hexdigest()[:32]


def new_bulk_job_id(user_id: int | None) -> str:
    """A job id only ``user_id`` can open the result stream for (nonce + signature)."""
    from uuid import uuid4

    nonce = uuid4().hex
    return nonce + _bulk_job_signature(user_id, nonce)


def bulk_job_owned_by(job: str, user_id: int | None) -> bool:
    """True when ``job`` was issued by ``new_bulk_job_id`` for ``user_id``."""
    import hmac

    if len(job) != 64 or any(c not in "0123456789abcdef" for c in job):
        return False
    return hmac.compare_digest(job[32:], _bulk_job_signature(user_id, job[:32]))


class BulkExportPrepareRequest(BaseModel):
    """Request for async bulk subtitle export."""

    file_uuids: list[str]
    subtitle_format: str = "srt"
    include_speakers: bool = True


@router.post("/bulk-export/prepare", dependencies=[Depends(refuse_under_support_grant)])
def prepare_bulk_export(
    http_request: Request,
    request: BulkExportPrepareRequest = Body(...),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),
    ctx: RequestContext = Depends(get_current_context),
) -> dict[str, str]:
    """Queue an async bulk subtitle export and return a job id.

    The ZIP is built on the ``download`` worker, uploaded to object storage, and
    delivered to the browser as a presigned URL over the ``bulk-export-stream`` SSE
    channel — the API never proxies the archive bytes. UUIDs are permission-filtered
    here so the worker can trust the resolved file ids for sharing/tenant scope; the
    worker separately RE-CHECKS quarantine at run time (issue #818), since a takedown
    can land in the gap between this dispatch and the build.

    Redaction is applied on the worker with **this** user's effective policy; files
    whose detection scan has not finished are skipped there rather than exported raw
    (the single-file endpoint answers 409 for the same condition).
    """
    if not request.file_uuids:
        raise HTTPException(status_code=400, detail="No file UUIDs provided")
    if len(request.file_uuids) > 100:
        raise HTTPException(status_code=400, detail="Maximum 100 files per export")
    if request.subtitle_format.lower() not in ("srt", "webvtt", "txt"):
        raise HTTPException(
            status_code=400, detail=f"Unsupported format: {request.subtitle_format}"
        )

    file_specs: list[tuple[int, str]] = []
    exported_files = []
    for file_uuid in request.file_uuids:
        try:
            media_file = get_file_by_uuid_with_permission(
                db,
                file_uuid,
                current_user.id,
                bypass=ctx.bypass,
                organization_id=ctx.org_id,
            )
        except (HTTPException, DomainError):
            continue  # inaccessible file — skip silently, mirrors prior per-file skip
        if media_file.status != "completed":
            continue
        filename = str(media_file.filename)
        base = download_base_name(filename, live=bool(media_file.live))
        file_specs.append((media_file.id, base))
        exported_files.append(media_file)

    if not file_specs:
        raise HTTPException(
            status_code=404,
            detail="No accessible completed files to export.",
        )

    from app.tasks.files.media_download import prepare_bulk_subtitles_task

    # One event per file, so "everything that happened to this file" finds a bulk export; the
    # archive is built on a worker, so the request IS the event.
    for exported in exported_files:
        record_content_event(
            db,
            http_request,
            event=AuditEventType.CONTENT_EXPORT,
            actor=current_user,
            resource=AuditedResource.file(exported),
            details={
                "surface": "bulk",
                "format": request.subtitle_format.lower(),
                "file_count": len(exported_files),
            },
            dedup=False,
            bypass=ctx.bypass,
        )

    job_id = new_bulk_job_id(current_user.id)
    prepare_bulk_subtitles_task.delay(
        file_specs=file_specs,
        subtitle_format=request.subtitle_format,
        include_speakers=request.include_speakers,
        job_id=job_id,
        # The subject whose redaction policy masks the archive — the REQUESTING user,
        # matching the single-file export beside it (issue #85). The worker re-resolves
        # the policy from this id at run time; nothing about the policy is sent here.
        user_id=current_user.id,
        # The requester's active tenant scope, so the worker's re-resolve actually
        # consults a registered per-org redaction floor (issue #982/#987, #988).
        organization_id=ctx.org_id,
    )
    return {"status": "processing", "job_id": job_id}


def sse(event: str, payload: dict) -> str:
    """One Server-Sent-Events frame. Named ``sse`` so the SSE contract guard scans its calls."""
    import json as _json

    return f"event: {event}\ndata: {_json.dumps(payload)}\n\n"


def _export_error_frame(data: dict) -> str:
    """The ``error`` frame for a worker-reported failure.

    ``code`` stays one fixed literal slug (``test_chat_sse_contract.py`` pins it structurally);
    the worker's ``reason`` is passed through only when it is a known key, and its sentence is
    then ours, never the worker's free text.
    """
    reason = data.get("reason")
    if reason in DOCUMENT_EXPORT_ERRORS:
        return sse(
            "error",
            {"code": "export_failed", "reason": reason, "message": DOCUMENT_EXPORT_ERRORS[reason]},
        )
    return sse("error", {"code": "export_failed", "message": data.get("message", "Export failed.")})


def _cached_outcome_frame(cached: bytes | str, requester_id: int) -> str:
    """The frame for a cached outcome: ``ready`` for a result, ``error`` for a failure.

    A document export can fail before the browser has opened the stream (a pending redaction
    scan is refused in milliseconds), so a failure is cached exactly like a result and a late
    subscriber is told, instead of waiting on an event that was already sent.

    A cached RESULT carries a presigned URL, so it is replayed only after the files it holds
    are re-checked: one taken down since the export finished (``hidden_from_requester``) is
    refused, and so is a result that does not say which files it holds (fail closed). Runs
    synchronously; the caller hands it to a worker thread.
    """
    import json as _json

    from app.services.takedown.media_revocation_cache import hidden_from_requester

    outcome = _json.loads(cached)
    if outcome.get("status") == "error":
        return _export_error_frame(outcome)
    file_ids = outcome.get("file_ids")
    if not isinstance(file_ids, list) or hidden_from_requester(file_ids, requester_id):
        return _export_error_frame({"reason": "unavailable"})
    return sse("ready", {k: v for k, v in outcome.items() if k != "file_ids"})


@router.get(
    "/bulk-export-stream",
    dependencies=[Depends(refuse_under_support_grant)],
    response_class=StreamingResponse,
    responses=event_stream_response("Progress of the bulk export as Server-Sent Events."),
)
def bulk_export_stream(
    job: str = Query(..., description="Job id returned by /bulk-export/prepare"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_user),  # cookie-auth gates the stream
) -> StreamingResponse:
    """Server-Sent Events stream for an async bulk export.

    Events: ``progress`` (status text), ``ready`` (``{url, filename, exported, skipped}``),
    ``error`` (``{message}``). The reconnect-safe result cache is read both before and
    after subscribing, so a dropped EventSource — or a job that finishes inside the
    subscribe window (issue #334) — still delivers without polling.

    The job id is signed for the user who prepared it; anyone else gets 404.
    """
    requester_id = current_user.id
    # Authentication opened a transaction on the request's session, and FastAPI closes it
    # only after the response is SENT, i.e. when the export finishes. Nothing below
    # touches the database, so give the pooled connection back now.
    db.close()
    if not bulk_job_owned_by(job, requester_id):
        raise HTTPException(status_code=404, detail="Export job not found")

    import asyncio
    import contextlib
    import json as _json

    from redis.exceptions import RedisError
    from redis.exceptions import TimeoutError as RedisTimeoutError

    from app.core.redis import get_async_redis
    from app.services.files.download_events import bulk_export_channel

    async def event_stream() -> AsyncIterator[str]:
        # The whole generator is iterated ON the event loop, so every Redis call in it
        # must be async. The result-cache read used to go through the synchronous
        # ``get_request_redis()`` singleton, stalling every other request for the round trip
        # (issue #320); it now shares the async client already used for the pub/sub.
        client = get_async_redis()

        async def ready_frame() -> str | None:
            """SSE frame if the worker already cached an outcome (result or error), else None."""
            cached = await client.get(f"bulk_export_result:{job}")
            if not cached:
                return None
            return await asyncio.to_thread(_cached_outcome_frame, cached, requester_id)

        # 1. Already finished? deliver immediately (covers reconnects after completion).
        frame = await ready_frame()
        if frame:
            yield frame
            return

        pubsub = client.pubsub()
        await pubsub.subscribe(bulk_export_channel(job))
        try:
            # 2. RE-CHECK after subscribing (issue #334, mirroring #284 A1.22).
            #
            # A single check-then-subscribe has a lost-wakeup race: a worker that
            # finishes in the gap writes the result key and publishes to an empty
            # channel, and this stream then waits on `get_message` forever for an
            # event that already happened — the export appears to hang while the
            # ZIP sits ready in object storage. Re-reading after subscribing means
            # the completion is either buffered on the subscription or visible to
            # this second read; it cannot fall between them.
            frame = await ready_frame()
            if frame:
                yield frame
                return

            yield sse("progress", {"message": "Preparing export…", "progress": 0})
            while True:
                try:
                    msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=15.0)
                except (TimeoutError, RedisTimeoutError):
                    yield ": keepalive\n\n"
                    continue
                except RedisError as e:
                    logger.warning(f"Bulk export SSE pubsub error for job {job}: {e}")
                    yield sse(
                        "error",
                        {
                            "code": "connection_interrupted",
                            "message": "Connection interrupted.",
                        },
                    )
                    return
                if msg is None:
                    yield ": keepalive\n\n"
                    continue
                try:
                    data = _json.loads(msg["data"])
                except (ValueError, TypeError):
                    logger.warning("Skipping malformed bulk export event payload", exc_info=True)
                    continue
                status = data.get("status")
                if status == "completed" and data.get("url"):
                    yield sse("ready", data)
                    return
                if status == "error":
                    # `data`'s "message" is worker-published free text (issue #611's
                    # class of concern) unless it carries a known `reason`; "code" stays a
                    # fixed literal slug so the SSE contract guard
                    # (test_chat_sse_contract.py) can pin it structurally.
                    yield _export_error_frame(data)
                    return
                yield sse("progress", data)
        finally:
            # Only reached once subscribed — unsubscribing an unsubscribed pubsub
            # would open a connection just to tear it down.
            # Returns the pub/sub connection to the shared pool; the client stays open.
            with contextlib.suppress(Exception):
                await pubsub.unsubscribe(bulk_export_channel(job))
                await pubsub.close()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

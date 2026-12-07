"""Render a file's playback ahead of time and keep it beside the original (``pre_render`` mode).

The engine does the work: ``PUT /v1/playback/renders/{sid}`` starts an unthrottled render of the
same rendition a viewer would get, and polling ``GET`` drives it (``engine_client/playback.py``).
:func:`advance` is one step of that conversation, so a Celery task can wait on the engine with
retries instead of a sleeping worker. When the engine reports ``done`` the playlist, init segment
and segments are read back and stored under ``<storage_path>.hls/``, and ``media_file.playback_path``
points at the playlist (``pre_render_storage``).
"""

from __future__ import annotations

import enum
import io
import logging
from dataclasses import dataclass

from kombu.exceptions import KombuError

from app.core import constants
from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.db.session_utils import session_scope
from app.engine_client import playback as engine_playback
from app.services import minio_service
from app.services.minio_service import get_internal_presigned_url
from app.services.playback import pre_render_storage
from app.services.playback import queries
from app.services.playback.decision import PlaybackRoute
from app.services.playback.decision import effective_route
from app.services.playback.settings import get_settings

logger = logging.getLogger(__name__)

#: Celery task names, dispatched by name: services never import tasks (import-linter).
RENDER_TASK = "media.pre_render_playback"
BACKFILL_TASK = "media.backfill_pre_render_playback"

_SOURCE_URL_TTL_SECONDS = 3600
_CONTENT_TYPES = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".mp4": "video/mp4",
    ".m4s": "video/iso.segment",
}


class Step(enum.StrEnum):
    """What one :func:`advance` found."""

    PENDING = "pending"
    STORED = "stored"
    ALREADY = "already"
    NOT_NEEDED = "not_needed"
    GONE = "gone"
    FAILED = "failed"


@dataclass(frozen=True)
class Advance:
    """The outcome of one step; ``PENDING`` means ask again later."""

    step: Step
    done: int = 0
    total: int = 0


def _spec(
    row: queries.PreRenderRow, route: PlaybackRoute, max_height: int
) -> engine_playback.SessionSpec:
    return engine_playback.SessionSpec(
        file_uuid=row.uuid,
        source_url=get_internal_presigned_url(row.storage_path, expires=_SOURCE_URL_TTL_SECONDS),
        route=route.value,
        audio_stream_index=row.audio_stream_index,
        max_height=max_height,
        # A pre-render is background work: take the card when it is free, as viewers do.
        video_encoder="auto",
    )


def _upload(key: str, data: bytes) -> None:
    content_type = _CONTENT_TYPES.get(key[key.rfind(".") :], "application/octet-stream")
    minio_service.upload_file(io.BytesIO(data), len(data), key, content_type)


def _store(row: queries.PreRenderRow, total: int) -> None:
    """Copy the finished render from the engine into the media bucket, playlist last."""
    sid = row.uuid
    prefix = pre_render_storage.prefix_of(row.storage_path)
    _upload(f"{prefix}init.mp4", engine_playback.read_rendered(sid, "init.mp4"))
    for n in range(total):
        _upload(f"{prefix}seg/{n}.m4s", engine_playback.read_rendered(sid, f"seg/{n}.m4s"))
    # The playlist is what marks the render as complete, so it goes last.
    _upload(
        pre_render_storage.playlist_key(row.storage_path),
        engine_playback.read_rendered(sid, constants.PLAYBACK_PRE_RENDER_PLAYLIST),
    )


def advance(file_uuid: str) -> Advance:
    """Take one step toward a stored render of ``file_uuid``.

    Registers the render with the engine (idempotent), asks how far it is and, once it is done,
    stores it. The caller repeats while the answer is ``PENDING``.

    Raises:
        PlaybackUnavailableError: The engine is unreachable or refused; the caller retries.
    """
    with session_scope() as db:
        row = queries.pre_render_row(db, file_uuid)
        settings = get_settings(db)
    if row is None:
        return Advance(Step.GONE)
    if pre_render_storage.is_stored_render(row.playback_path):
        return Advance(Step.ALREADY)
    route = effective_route(row.playback_profile, settings.video_transcode)
    if route is PlaybackRoute.DIRECT:
        return Advance(Step.NOT_NEEDED)

    try:
        engine_playback.register_render(row.uuid, _spec(row, route, settings.max_height))
    except engine_playback.PlaybackBusyError:
        return Advance(Step.PENDING)
    progress = engine_playback.render_progress(row.uuid)
    if progress.state == "failed":
        return Advance(Step.FAILED)
    if progress.state != "done":
        return Advance(Step.PENDING, progress.done, progress.total)

    _store(row, progress.total)
    with session_scope() as db:
        still_there = queries.pre_render_row(db, file_uuid) is not None
        if still_there:
            # False when another run linked it first: the same objects, nothing to undo.
            queries.set_pre_render_path(
                db, row.id, pre_render_storage.playlist_key(row.storage_path)
            )
    if not still_there:
        # The file was deleted while this ran: leave no orphan objects behind.
        pre_render_storage.delete_playback_artifact(
            pre_render_storage.playlist_key(row.storage_path)
        )
        return Advance(Step.GONE)
    engine_playback.close_session(row.uuid)
    logger.info("Stored the pre-rendered playback of file %s (%d segments)", row.id, progress.total)
    return Advance(Step.STORED, progress.total, progress.total)


def queue_pre_render(file_uuid: str) -> None:
    """Queue the pre-render of one file, at maintenance priority. Never raises.

    A broker outage must not fail the caller (an upload's preprocessing); the admin backfill
    reaches the file later.
    """
    try:
        celery_app.send_task(
            RENDER_TASK, args=[file_uuid], priority=CPUPriority.MAINTENANCE, retry=False
        )
    except (KombuError, OSError):
        logger.warning("Could not queue the pre-render of file %s", file_uuid, exc_info=True)


def queue_pre_render_if_enabled(file_id: int) -> None:
    """After a file's profile is stored: queue its pre-render when ``storage_mode`` asks for one."""
    with session_scope() as db:
        if get_settings(db).storage_mode != "pre_render":
            return
        file_uuid = queries.file_uuid_of(db, file_id)
    if file_uuid:
        queue_pre_render(file_uuid)


def queue_backfill() -> None:
    """Queue the admin backfill: every available file that still needs a stored render.

    Raises:
        KombuError, OSError: The broker is unreachable; the admin sees the failure and retries.
    """
    celery_app.send_task(BACKFILL_TASK, priority=CPUPriority.MAINTENANCE, retry=False)

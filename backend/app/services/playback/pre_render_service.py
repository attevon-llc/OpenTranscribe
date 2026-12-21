"""Render a file's playback ahead of time and keep it beside the original (``pre_render`` mode).

The engine does the work: ``PUT /v1/playback/renders/{sid}`` starts an unthrottled render of the
same rendition a viewer would get, and polling ``GET`` drives it (``engine_client/playback.py``).
:func:`advance` is one step of that conversation, so a Celery task can wait on the engine with
retries instead of a sleeping worker. When the engine reports ``done`` the playlist, init segment
and segments are read back and stored under ``<storage_path>.hls/``, and ``media_file.playback_path``
points at the playlist with a record of the route, track and height it was made for
(``pre_render_storage``). A stored render made for other settings (an admin changed
``playback.max_height`` or the transcode setting) is retired and rendered again.
"""

from __future__ import annotations

import enum
import io
import logging
from dataclasses import dataclass
from typing import Any

from kombu.exceptions import KombuError

import app.core.constants.playback as playback_constants
import app.services.storage.objects as objects_minio_service
from app.core.celery import celery_app
from app.core.queues import CPUPriority
from app.db.session_utils import session_scope
from app.engine_client import playback as engine_playback
from app.services.playback import pre_render_storage
from app.services.playback import queries
from app.services.playback.decision import PlaybackRoute
from app.services.playback.decision import effective_route
from app.services.playback.settings import PlaybackSettings
from app.services.playback.settings import get_settings
from app.services.storage.presigned import get_internal_presigned_url

logger = logging.getLogger(__name__)

#: Celery task names, dispatched by name: services never import tasks (import-linter).
RENDER_TASK = "media.pre_render_playback"
BACKFILL_TASK = "media.backfill_pre_render_playback"

_SOURCE_URL_TTL_SECONDS = 3600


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
    content_type = pre_render_storage.content_type_of(key)
    objects_minio_service.upload_file(io.BytesIO(data), len(data), key, content_type)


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
        engine_playback.read_rendered(sid, playback_constants.PLAYBACK_PRE_RENDER_PLAYLIST),
    )


def needs_render(row: queries.PreRenderRow, settings: PlaybackSettings) -> bool:
    """Whether ``row`` needs a (new) stored render under ``settings``: an HLS route, no fresh one."""
    route = effective_route(row.playback_profile, settings.video_transcode)
    if route is PlaybackRoute.DIRECT:
        return False
    return _fresh(row, route, settings) is None


def _fresh(
    row: queries.PreRenderRow, route: PlaybackRoute, settings: PlaybackSettings
) -> int | None:
    return pre_render_storage.fresh_segments(
        row.playback_profile,
        row.playback_path,
        route=route,
        max_height=settings.max_height,
        audio_stream_index=row.audio_stream_index,
    )


def _retire(row: queries.PreRenderRow) -> None:
    """Unlink a stored render made for other settings, then delete its objects."""
    stale = str(row.playback_path)
    with session_scope() as db:
        unlinked = queries.retire_stored_render(db, row.id, stale)
    if unlinked:
        pre_render_storage.delete_playback_artifact(stale)
        logger.info("Retired the stale stored render of file %s", row.id)


def advance(file_uuid: str) -> Advance:
    """Take one step toward a stored render of ``file_uuid``.

    Registers the render with the engine (idempotent), asks how far it is and, once it is done,
    stores it. A stored render made for other settings is retired first. The caller repeats
    while the answer is ``PENDING``.

    Raises:
        PlaybackUnavailableError: The engine is unreachable or refused; the caller retries.
    """
    with session_scope() as db:
        row = queries.pre_render_row(db, file_uuid)
        settings = get_settings(db)
    if row is None:
        return Advance(Step.GONE)
    route = effective_route(row.playback_profile, settings.video_transcode)
    if pre_render_storage.is_stored_render(row.playback_path):
        if route is not PlaybackRoute.DIRECT and _fresh(row, route, settings) is not None:
            return Advance(Step.ALREADY)
        _retire(row)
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

    with session_scope() as db:
        if queries.pre_render_row(db, row.uuid) is None:
            return Advance(Step.GONE)
    _store(row, progress.total)
    record = pre_render_storage.render_record(
        route, settings.max_height, row.audio_stream_index, progress.total
    )
    if not _link(row, record):
        # The file became unavailable while this ran: leave no orphan or untagged objects.
        pre_render_storage.delete_playback_artifact(
            pre_render_storage.playlist_key(row.storage_path)
        )
        return Advance(Step.GONE)
    engine_playback.close_session(row.uuid)
    logger.info("Stored the pre-rendered playback of file %s (%d segments)", row.id, progress.total)
    return Advance(Step.STORED, progress.total, progress.total)


def _link(row: queries.PreRenderRow, record: dict[str, Any]) -> bool:
    """Point the file at its stored render; ``False`` when the file is no longer available."""
    playlist = pre_render_storage.playlist_key(row.storage_path)
    with session_scope() as db:
        if queries.set_pre_render_path(db, row.id, playlist, record):
            return True
        if queries.pre_render_row(db, row.uuid) is not None:
            # Another run linked it first: the same objects, nothing to undo.
            return True
        # Unavailable. If another run had linked these objects, this one's uploads replaced
        # them (dropping a takedown's tags), so unlink before the caller deletes them.
        queries.retire_stored_render(db, row.id, playlist)
    return False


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

    "Needs" includes a render made for settings that have changed since (:func:`needs_render`).

    Raises:
        KombuError, OSError: The broker is unreachable; the admin sees the failure and retries.
    """
    celery_app.send_task(BACKFILL_TASK, priority=CPUPriority.MAINTENANCE, retry=False)


def rerender_after_change(before: PlaybackSettings, after: PlaybackSettings) -> bool:
    """Queue the backfill when an admin change makes stored renders stale. Never raises.

    Under ``pre_render``, a new ``max_height`` (or a transcode setting that changes the route) makes
    every render made under the old value stale; the backfill renders exactly those again
    (:func:`needs_render`). A broker outage is logged: the admin's own backfill action still works.

    Returns:
        Whether the backfill was queued.
    """
    if after.storage_mode != "pre_render":
        return False
    if (before.max_height, before.video_transcode) == (after.max_height, after.video_transcode):
        return False
    try:
        queue_backfill()
    except (KombuError, OSError):
        logger.warning("Could not queue the re-render after a playback change", exc_info=True)
        return False
    return True

"""Open an HLS playback session: register it with the engine and mint the viewer's URL.

The engine prepares the session (it spools the original, probes it, builds the playlist) from the
registration; the viewer's URL is ``<api>/files/{uuid}/hls/{token}/main.m3u8``, served by
``api/endpoints/files/playback.py``. Everything the engine needs to re-create a session it lost in
a restart is in the token, so the proxy can register it again from the token alone
(:func:`reregister`). A file whose stored pre-render fits the request gets a ``stored`` token
instead (:func:`open_stored`): the proxy reads that render from object storage and the engine is
never asked.
"""

from __future__ import annotations

import math
import time
import uuid

import app.core.constants.playback as playback_constants
from app.core.config import settings
from app.db.session_utils import session_scope
from app.engine_client import playback as engine_playback
from app.services.playback import queries
from app.services.playback import tokens
from app.services.playback.decision import PlaybackRoute
from app.services.storage.minio_service import get_internal_presigned_url

#: How long the engine has to fetch the original after a registration.
_SOURCE_URL_TTL_SECONDS = 3600


def segment_bound(duration: float | None) -> int:
    """An upper bound on a file's segment count, for rejecting an absurd ``seg/<n>`` early.

    The engine's own count (from its probe) is exact and still enforced; this only keeps the proxy
    from forwarding a number no playlist could hold. One extra segment absorbs the difference
    between the stored and the engine's duration.
    """
    if not duration or duration <= 0:
        return playback_constants.PLAYBACK_UNKNOWN_DURATION_SEGMENTS
    return math.ceil(duration / playback_constants.PLAYBACK_SEGMENT_SECONDS) + 1


def _spec(token: tokens.PlaybackToken, storage_path: str) -> engine_playback.SessionSpec:
    return engine_playback.SessionSpec(
        file_uuid=token.file_uuid,
        source_url=get_internal_presigned_url(storage_path, expires=_SOURCE_URL_TTL_SECONDS),
        route=token.route,
        audio_stream_index=token.audio_stream_index,
        max_height=token.max_height,
        video_encoder=token.video_encoder,
    )


def open_session(
    *,
    file_uuid: str,
    storage_path: str,
    viewer_id: int,
    owner_id: int,
    org_id: int | None,
    route: PlaybackRoute,
    audio_stream_index: int | None,
    max_height: int,
    video_encoder: str,
    duration: float | None,
    ttl_seconds: int,
) -> str:
    """Register a new session with the engine and return the viewer's playlist URL.

    Raises:
        PlaybackBusyError: The engine is at ``playback.max_sessions``.
        PlaybackUnavailableError: The engine cannot serve playback.
    """
    token = tokens.PlaybackToken(
        file_uuid=file_uuid,
        user_id=viewer_id,
        owner_id=owner_id,
        org_id=org_id,
        session_id=str(uuid.uuid4()),
        route=route.value,
        audio_stream_index=audio_stream_index,
        max_height=max_height,
        expires_at=int(time.time()) + ttl_seconds,
        segment_count=segment_bound(duration),
        video_encoder=video_encoder,
    )
    engine_playback.register_session(token.session_id, _spec(token, storage_path))
    return _url(file_uuid, token)


def _url(file_uuid: str, token: tokens.PlaybackToken) -> str:
    return f"{settings.API_PREFIX}/files/{file_uuid}/hls/{tokens.issue(token)}/main.m3u8"


def open_stored(
    *,
    file_uuid: str,
    viewer_id: int,
    owner_id: int,
    org_id: int | None,
    route: PlaybackRoute,
    audio_stream_index: int | None,
    max_height: int,
    segments: int,
    ttl_seconds: int,
) -> str:
    """The viewer's playlist URL for the file's stored pre-render (``segments`` of them).

    Nothing is registered anywhere: the token carries ``source = stored`` and the render's exact
    segment count.
    """
    token = tokens.PlaybackToken(
        file_uuid=file_uuid,
        user_id=viewer_id,
        owner_id=owner_id,
        org_id=org_id,
        session_id=str(uuid.uuid4()),
        route=route.value,
        audio_stream_index=audio_stream_index,
        max_height=max_height,
        expires_at=int(time.time()) + ttl_seconds,
        segment_count=segments,
        source=tokens.SOURCE_STORED,
    )
    return _url(file_uuid, token)


def reregister(token: tokens.PlaybackToken, storage_path: str) -> None:
    """Register ``token``'s session again after the engine answered 404 for it (a restart).

    Raises:
        PlaybackBusyError: The engine is at ``playback.max_sessions``.
        PlaybackUnavailableError: The engine cannot serve playback.
    """
    engine_playback.register_session(token.session_id, _spec(token, storage_path))


def authorize(token: tokens.PlaybackToken) -> str | None:
    """Re-check, against the database, that ``token`` may still play its file: one indexed SELECT.

    The signature only proves we minted the token; this proves the file is still there, available
    (not trashed, quarantined or deleted), in the same tenant and with the same owner. It opens and
    closes its own session, so nothing is held while a segment streams.

    Returns:
        The original's object key (what a re-registration needs), or ``None`` when the token no
        longer plays anything.
    """
    with session_scope() as db:
        row = queries.access_row(db, token.file_uuid)
    if row is None or not row.storage_path:
        return None
    if row.organization_id != token.org_id or row.user_id != token.owner_id:
        return None
    return row.storage_path

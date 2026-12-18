"""What the player loads for a media file: the original, or an HLS session.

``resolve_delivery`` is the one place that turns a file's stored profile, the admin settings and
the engine's availability into an answer, for ``/stream-url``, ``POST /playback-session`` and the
speaker preview. A stored pre-render made for the current settings plays from object storage
without the engine; any other HLS route opens an engine session. The decision itself is ``decision.classify`` (run at preprocess); here it is only
read, and a file the client says it cannot play is demoted from ``direct`` to HLS.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.engine_client import playback as engine_playback
from app.engine_client.errors import EngineError
from app.models.media import MediaFile
from app.services.playback import pre_render_storage
from app.services.playback import queries
from app.services.playback import session_service
from app.services.playback.decision import PlaybackRoute
from app.services.playback.decision import build_profile
from app.services.playback.decision import effective_route
from app.services.playback.probe import probe_original
from app.services.playback.settings import PlaybackSettings
from app.services.playback.settings import get_settings
from app.services.storage.minio_service import get_file_url
from app.services.storage.minio_service import get_internal_presigned_url
from app.utils.media_types import normalize_media_content_type

logger = logging.getLogger(__name__)

#: ``Delivery.playback`` values (the player's ``PlaybackMode``).
ORIGINAL = "original"
#: The original's picture, re-wrapped (and its sound re-encoded) as HLS: nothing is lost.
REMUXED = "remuxed"
TRANSCODED = "transcoded"
CONVERTED = "converted"
AUDIO_ONLY = "audio_only"
UNAVAILABLE = "unavailable"

HLS_CONTENT_TYPE = "application/vnd.apple.mpegurl"


class PlaybackReason(enum.StrEnum):
    """Why the player asks for a session."""

    SERVER_ROUTE = "server_route"
    CLIENT_CODEC = "client_codec"
    MEDIA_ERROR = "media_error"
    EXPIRED = "expired"


@dataclass(frozen=True)
class Delivery:
    """The answer: a URL, what it serves, and how it is delivered."""

    url: str
    content_type: str
    playback: str
    delivery: str
    mime: str | None
    expires_in: int

    def as_dict(self) -> dict[str, Any]:
        """The wire fields shared by ``/stream-url`` and ``/playback-session``."""
        return {
            "url": self.url,
            "content_type": self.content_type,
            "playback": self.playback,
            "delivery": self.delivery,
            "mime": self.mime,
            "expires_in": self.expires_in,
        }


#: Deadline of the one probe a request may make: a legacy row with no profile, whose original the
#: client just said it cannot play. The handlers that reach it are sync (FastAPI runs them in its
#: threadpool), so the event loop never waits on it, and the engine reads only the header.
REQUEST_PROBE_TIMEOUT_SECONDS = 15.0


def ensure_profile(db: Session, media_file: MediaFile) -> dict[str, Any] | None:
    """The file's profile, probing (in the engine) and storing it first when a legacy row has none.

    Only a row from before the playback backfill reached it has no profile, and only a client
    that cannot play the original asks for it, so this probe is rare; it is bounded by
    :data:`REQUEST_PROBE_TIMEOUT_SECONDS`. ``None`` when the engine cannot answer.
    """
    if media_file.playback_profile:
        return dict(media_file.playback_profile)
    if not media_file.storage_path:
        return None
    url = get_internal_presigned_url(str(media_file.storage_path), expires=600)
    try:
        probe = probe_original(url, timeout_s=REQUEST_PROBE_TIMEOUT_SECONDS)
    except EngineError:
        logger.warning("Cannot probe file %s for playback", media_file.id, exc_info=True)
        return None
    profile = build_profile(probe, media_file.audio_stream_index)
    queries.store_profile(db, int(media_file.id), profile)
    db.commit()
    return profile


def _forced_route(profile: dict[str, Any], settings: PlaybackSettings) -> PlaybackRoute:
    """The HLS route for a file the server called ``direct`` but the client cannot play."""
    if profile.get("vcodec") and settings.video_transcode == "auto":
        return PlaybackRoute.HLS_VIDEO
    if profile.get("acodec"):
        return PlaybackRoute.HLS_AUDIO
    return PlaybackRoute.DIRECT


def _demoted_route(route: PlaybackRoute, settings: PlaybackSettings) -> PlaybackRoute:
    """The route for a client that cannot decode a copied picture: re-encode it, if allowed."""
    if route is not PlaybackRoute.HLS_COPY:
        return route
    return (
        PlaybackRoute.HLS_VIDEO if settings.video_transcode == "auto" else PlaybackRoute.HLS_AUDIO
    )


def _playback_label(route: PlaybackRoute, profile: dict[str, Any]) -> str:
    if route is PlaybackRoute.HLS_COPY:
        return REMUXED
    if route is PlaybackRoute.HLS_VIDEO:
        return TRANSCODED
    return AUDIO_ONLY if profile.get("vcodec") else CONVERTED


def original_content_type(media_file: MediaFile) -> str:
    """The type the original is served as: its stored type, normalised for the player.

    Rows from before issue #1044 can hold an alias such as ``audio/vnd.wave`` that the player's
    ``<source type>`` rejects.
    """
    return (
        normalize_media_content_type(str(media_file.content_type or ""))
        or "application/octet-stream"
    )


def _original(
    media_file: MediaFile, profile: dict[str, Any] | None, playback: str, ttl_seconds: int
) -> Delivery:
    content_type = original_content_type(media_file)
    url = get_file_url(str(media_file.storage_path), expires=ttl_seconds, content_type=content_type)
    return Delivery(
        url=url,
        content_type=content_type,
        playback=playback,
        delivery="progressive",
        mime=(profile or {}).get("mime"),
        expires_in=ttl_seconds,
    )


def resolve_delivery(
    db: Session,
    media_file: MediaFile,
    *,
    viewer_id: int,
    ttl_seconds: int,
    reason: PlaybackReason = PlaybackReason.SERVER_ROUTE,
) -> Delivery:
    """Decide how ``media_file`` plays for ``viewer_id`` and return the URL to load.

    Args:
        db: The request's session (a legacy row's profile is probed and stored on it).
        media_file: A file the viewer may read, with a stored original.
        viewer_id: The signed-in user, recorded in the session token.
        ttl_seconds: URL lifetime (already capped under a support-access grant).
        reason: Anything but ``server_route`` is the client asking for HLS because it cannot play
            the original, so a ``direct`` route is demoted.

    Raises:
        PlaybackBusyError: The engine is at ``playback.max_sessions`` (the player retries).
    """
    settings = get_settings(db)
    forced = reason is not PlaybackReason.SERVER_ROUTE
    profile = ensure_profile(db, media_file) if forced else media_file.playback_profile
    route = effective_route(profile, settings.video_transcode)
    if forced and route is PlaybackRoute.DIRECT and profile:
        route = _forced_route(profile, settings)
    elif reason in (PlaybackReason.CLIENT_CODEC, PlaybackReason.MEDIA_ERROR):
        # The client cannot decode the copied picture of its session (or it failed): transcode.
        route = _demoted_route(route, settings)
    if route is PlaybackRoute.DIRECT or not profile:
        return _original(media_file, profile, ORIGINAL, ttl_seconds)

    stored = _stored_render(media_file, profile, route, settings, viewer_id, ttl_seconds)
    if stored is not None:
        return _hls(stored, route, profile, ttl_seconds)
    if not engine_playback.playback_available():
        return _original(media_file, profile, UNAVAILABLE, ttl_seconds)
    try:
        url = session_service.open_session(
            file_uuid=str(media_file.uuid),
            storage_path=str(media_file.storage_path),
            viewer_id=viewer_id,
            owner_id=int(media_file.user_id),
            org_id=None if media_file.organization_id is None else int(media_file.organization_id),
            route=route,
            audio_stream_index=media_file.audio_stream_index,
            max_height=settings.max_height,
            video_encoder=settings.video_encoder,
            duration=profile.get("duration"),
            ttl_seconds=ttl_seconds,
        )
    except engine_playback.PlaybackUnavailableError:
        logger.warning("Engine playback unavailable for file %s", media_file.id, exc_info=True)
        return _original(media_file, profile, UNAVAILABLE, ttl_seconds)
    return _hls(url, route, profile, ttl_seconds)


def _stored_render(
    media_file: MediaFile,
    profile: dict[str, Any],
    route: PlaybackRoute,
    settings: PlaybackSettings,
    viewer_id: int,
    ttl_seconds: int,
) -> str | None:
    """The playlist URL of the file's stored pre-render when it fits this request, else ``None``.

    A render made for another route, track or (a transcode) ``max_height`` is stale and never
    served: the engine transcodes on demand until the backfill renders it again.
    """
    segments = pre_render_storage.fresh_segments(
        profile,
        media_file.playback_path,
        route=route,
        max_height=settings.max_height,
        audio_stream_index=media_file.audio_stream_index,
    )
    if segments is None:
        return None
    return session_service.open_stored(
        file_uuid=str(media_file.uuid),
        viewer_id=viewer_id,
        owner_id=int(media_file.user_id),
        org_id=None if media_file.organization_id is None else int(media_file.organization_id),
        route=route,
        audio_stream_index=media_file.audio_stream_index,
        max_height=settings.max_height,
        segments=segments,
        ttl_seconds=ttl_seconds,
    )


def _hls(url: str, route: PlaybackRoute, profile: dict[str, Any], ttl_seconds: int) -> Delivery:
    return Delivery(
        url=url,
        content_type=HLS_CONTENT_TYPE,
        playback=_playback_label(route, profile),
        delivery="hls",
        mime=profile.get("copy_mime") if route is PlaybackRoute.HLS_COPY else None,
        expires_in=ttl_seconds,
    )

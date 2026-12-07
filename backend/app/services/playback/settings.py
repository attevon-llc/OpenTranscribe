"""The two playback settings, DB-backed in ``SystemSettings`` (no restart, no ``.env`` var).

``playback.video_transcode``: ``auto`` re-encodes a video the browser cannot decode; ``off`` plays
its sound only. ``playback.max_height``: the tallest transcoded picture. Resource bounds (cache
size, sessions, threads) are deployment facts and live in the engine's TOML, not here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from sqlalchemy.orm import Session

from app.core import constants
from app.services import system_settings_service
from app.services.playback.decision import VideoTranscode
from app.services.scheduled_job_settings import int_value
from app.services.scheduled_job_settings import session_scope

KEY_VIDEO_TRANSCODE = "playback.video_transcode"
KEY_MAX_HEIGHT = "playback.max_height"


@dataclass(frozen=True)
class PlaybackSettings:
    """The effective playback settings."""

    video_transcode: VideoTranscode
    max_height: int


def _video_transcode(raw: str | None) -> VideoTranscode:
    value = (raw or "").strip().lower()
    if value in constants.PLAYBACK_VIDEO_TRANSCODE_MODES:
        return cast(VideoTranscode, value)
    return cast(VideoTranscode, constants.DEFAULT_PLAYBACK_VIDEO_TRANSCODE)


def _max_height(vals: dict[str, str | None]) -> int:
    height = int_value(vals, KEY_MAX_HEIGHT, constants.DEFAULT_PLAYBACK_MAX_HEIGHT)
    return (
        height
        if height in constants.PLAYBACK_MAX_HEIGHTS
        else constants.DEFAULT_PLAYBACK_MAX_HEIGHT
    )


def get_settings(db: Session | None = None) -> PlaybackSettings:
    """The playback settings (one SELECT); an unrecognised stored value reads as the default."""
    with session_scope(db) as s:
        vals = system_settings_service.get_settings_map(s, [KEY_VIDEO_TRANSCODE, KEY_MAX_HEIGHT])
    return PlaybackSettings(
        video_transcode=_video_transcode(vals.get(KEY_VIDEO_TRANSCODE)),
        max_height=_max_height(vals),
    )


def update_settings(
    db: Session, *, video_transcode: str | None = None, max_height: int | None = None
) -> PlaybackSettings:
    """Persist the given settings and return the effective set.

    Raises:
        ValueError: A value is not one of ``PLAYBACK_VIDEO_TRANSCODE_MODES`` / ``PLAYBACK_MAX_HEIGHTS``.
    """
    if video_transcode is not None:
        if video_transcode not in constants.PLAYBACK_VIDEO_TRANSCODE_MODES:
            raise ValueError(
                f"video_transcode must be one of {constants.PLAYBACK_VIDEO_TRANSCODE_MODES}"
            )
        system_settings_service.set_setting(
            db,
            KEY_VIDEO_TRANSCODE,
            video_transcode,
            "Play videos the browser cannot decode: auto (transcode) or off (sound only)",
        )
    if max_height is not None:
        if max_height not in constants.PLAYBACK_MAX_HEIGHTS:
            raise ValueError(f"max_height must be one of {constants.PLAYBACK_MAX_HEIGHTS}")
        system_settings_service.set_setting(
            db, KEY_MAX_HEIGHT, max_height, "Tallest transcoded playback picture, in pixels"
        )
    return get_settings(db)

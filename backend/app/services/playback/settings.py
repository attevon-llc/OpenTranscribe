"""The playback settings, DB-backed in ``SystemSettings`` (no restart, no ``.env`` var).

``playback.video_transcode``: ``auto`` re-encodes a video the browser cannot decode; ``off`` plays
its sound only. ``playback.max_height``: the tallest transcoded picture. ``playback.video_encoder``:
``auto`` encodes on the card's NVENC while one is free, ``cpu`` never does. Resource bounds (cache
size, sessions, threads, NVENC sessions) are deployment facts and live in the engine's TOML, not
here.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

from sqlalchemy.orm import Session

import app.core.constants.playback as playback_constants
from app.services.playback.decision import VideoTranscode
from app.services.system import system_settings_service
from app.services.system.scheduled_job_settings import int_value
from app.services.system.scheduled_job_settings import session_scope

KEY_VIDEO_TRANSCODE = "playback.video_transcode"
KEY_MAX_HEIGHT = "playback.max_height"
KEY_VIDEO_ENCODER = "playback.video_encoder"
KEY_STORAGE_MODE = "playback.storage_mode"


@dataclass(frozen=True)
class PlaybackSettings:
    """The effective playback settings."""

    video_transcode: VideoTranscode
    max_height: int
    video_encoder: str
    storage_mode: str


def _video_transcode(raw: str | None) -> VideoTranscode:
    value = (raw or "").strip().lower()
    if value in playback_constants.PLAYBACK_VIDEO_TRANSCODE_MODES:
        return cast(VideoTranscode, value)
    return cast(VideoTranscode, playback_constants.DEFAULT_PLAYBACK_VIDEO_TRANSCODE)


def _video_encoder(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return (
        value
        if value in playback_constants.PLAYBACK_VIDEO_ENCODERS
        else playback_constants.DEFAULT_PLAYBACK_VIDEO_ENCODER
    )


def _storage_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    return (
        value
        if value in playback_constants.PLAYBACK_STORAGE_MODES
        else playback_constants.DEFAULT_PLAYBACK_STORAGE_MODE
    )


def _max_height(vals: dict[str, str | None]) -> int:
    height = int_value(vals, KEY_MAX_HEIGHT, playback_constants.DEFAULT_PLAYBACK_MAX_HEIGHT)
    return (
        height
        if height in playback_constants.PLAYBACK_MAX_HEIGHTS
        else playback_constants.DEFAULT_PLAYBACK_MAX_HEIGHT
    )


def get_settings(db: Session | None = None) -> PlaybackSettings:
    """The playback settings (one SELECT); an unrecognised stored value reads as the default."""
    with session_scope(db) as s:
        vals = system_settings_service.get_settings_map(
            s, [KEY_VIDEO_TRANSCODE, KEY_MAX_HEIGHT, KEY_VIDEO_ENCODER, KEY_STORAGE_MODE]
        )
    return PlaybackSettings(
        video_transcode=_video_transcode(vals.get(KEY_VIDEO_TRANSCODE)),
        max_height=_max_height(vals),
        video_encoder=_video_encoder(vals.get(KEY_VIDEO_ENCODER)),
        storage_mode=_storage_mode(vals.get(KEY_STORAGE_MODE)),
    )


def update_settings(
    db: Session,
    *,
    video_transcode: str | None = None,
    max_height: int | None = None,
    video_encoder: str | None = None,
    storage_mode: str | None = None,
) -> PlaybackSettings:
    """Persist the given settings and return the effective set.

    Raises:
        ValueError: A value is not one of ``PLAYBACK_VIDEO_TRANSCODE_MODES`` /
            ``PLAYBACK_MAX_HEIGHTS`` / ``PLAYBACK_VIDEO_ENCODERS`` / ``PLAYBACK_STORAGE_MODES``.
    """
    if video_transcode is not None:
        if video_transcode not in playback_constants.PLAYBACK_VIDEO_TRANSCODE_MODES:
            raise ValueError(
                f"video_transcode must be one of {playback_constants.PLAYBACK_VIDEO_TRANSCODE_MODES}"
            )
        system_settings_service.set_setting(
            db,
            KEY_VIDEO_TRANSCODE,
            video_transcode,
            "Play videos the browser cannot decode: auto (transcode) or off (sound only)",
        )
    if max_height is not None:
        if max_height not in playback_constants.PLAYBACK_MAX_HEIGHTS:
            raise ValueError(f"max_height must be one of {playback_constants.PLAYBACK_MAX_HEIGHTS}")
        system_settings_service.set_setting(
            db, KEY_MAX_HEIGHT, max_height, "Tallest transcoded playback picture, in pixels"
        )
    if video_encoder is not None:
        if video_encoder not in playback_constants.PLAYBACK_VIDEO_ENCODERS:
            raise ValueError(
                f"video_encoder must be one of {playback_constants.PLAYBACK_VIDEO_ENCODERS}"
            )
        system_settings_service.set_setting(
            db,
            KEY_VIDEO_ENCODER,
            video_encoder,
            "Playback video encoder: auto (NVENC while a hardware session is free) or cpu",
        )
    if storage_mode is not None:
        if storage_mode not in playback_constants.PLAYBACK_STORAGE_MODES:
            raise ValueError(
                f"storage_mode must be one of {playback_constants.PLAYBACK_STORAGE_MODES}"
            )
        system_settings_service.set_setting(
            db,
            KEY_STORAGE_MODE,
            storage_mode,
            "Playback storage: on_demand (render when watched) or pre_render (render once, keep)",
        )
    return get_settings(db)

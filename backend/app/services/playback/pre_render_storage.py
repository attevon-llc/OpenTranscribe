"""Where a stored pre-render lives and how it is removed (``playback.storage_mode = pre_render``).

A pre-render is the engine's HLS rendition kept in the media bucket beside the original:
``<storage_path>.hls/main.m3u8``, ``init.mp4`` and ``seg/<n>.m4s``. ``media_file.playback_path``
names the playlist, which is the one marker that a file has a stored render. Everything that used
to delete ``playback_path`` as one object goes through :func:`delete_playback_artifact`, so the
whole prefix goes with it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core import constants
from app.services import minio_service

if TYPE_CHECKING:
    from app.services.storage_versions import RemovalResult

_PLAYLIST_TAIL = f"{constants.PLAYBACK_PRE_RENDER_SUFFIX}/{constants.PLAYBACK_PRE_RENDER_PLAYLIST}"


def prefix_of(storage_path: str) -> str:
    """The key prefix a file's stored render lives under (ends in ``/``)."""
    return f"{storage_path}{constants.PLAYBACK_PRE_RENDER_SUFFIX}/"


def playlist_key(storage_path: str) -> str:
    """The stored playlist's key: the value of ``media_file.playback_path``."""
    return f"{prefix_of(storage_path)}{constants.PLAYBACK_PRE_RENDER_PLAYLIST}"


def is_stored_render(playback_path: str | None) -> bool:
    """Whether ``playback_path`` names a stored render (rather than a single legacy object)."""
    return bool(playback_path) and str(playback_path).endswith(_PLAYLIST_TAIL)


def delete_playback_artifact(playback_path: str) -> RemovalResult:
    """Delete what ``media_file.playback_path`` points at: a stored render's whole prefix, or one object."""
    if is_stored_render(playback_path):
        return minio_service.delete_prefix(
            playback_path[: -len(constants.PLAYBACK_PRE_RENDER_PLAYLIST)]
        )
    return minio_service.delete_file(playback_path)

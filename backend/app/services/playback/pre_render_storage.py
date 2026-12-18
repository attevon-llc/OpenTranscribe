"""Where a stored pre-render lives, whether it still fits, how it is read and how it is removed.

A pre-render is the engine's HLS rendition kept in the media bucket beside the original
(``playback.storage_mode = pre_render``): ``<storage_path>.hls/main.m3u8``, ``init.mp4`` and
``seg/<n>.m4s``. ``media_file.playback_path`` names the playlist, which is the one marker that a
file has a stored render. Everything that used to delete ``playback_path`` as one object goes
through :func:`delete_playback_artifact`, so the whole prefix goes with it.

**The render record.** A render is made for one route, one audio track and, for a transcode, one
``playback.max_height``. What it was made for is kept beside the profile it was decided from,
``media_file.playback_profile["render"]`` (:func:`render_record`, written in the same UPDATE that
links ``playback_path``). :func:`fresh_segments` compares it with what a viewer would get now: an
admin who changes the height, or the transcode setting that picks the route, makes every render
made under the old value stale, and a stale render is never served (the engine transcodes on
demand) until the backfill renders it again. A render stored before records existed has none and
reads as stale, so it is rendered again once.

**Serving.** A fresh render plays from storage: the viewer's HLS URL is the same proxied path as an
engine session, its token says ``stored``, and :func:`open_part` streams the object (a byte range
when asked) after the proxy's per-request access check. The engine is not involved at all.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING
from typing import Any
from typing import Final

import app.core.constants.playback as playback_constants
import app.services.storage.errors as errors_minio_service
import app.services.storage.objects as objects_minio_service
from app.services.playback.decision import PlaybackRoute

if TYPE_CHECKING:
    from app.services.storage.storage_versions import RemovalResult

_PLAYLIST_TAIL = f"{playback_constants.PLAYBACK_PRE_RENDER_SUFFIX}/{playback_constants.PLAYBACK_PRE_RENDER_PLAYLIST}"

#: The key of the render record inside ``media_file.playback_profile``.
RENDER_KEY: Final = "render"

_CONTENT_TYPES: Final = {
    ".m3u8": "application/vnd.apple.mpegurl",
    ".mp4": "video/mp4",
    ".m4s": "video/iso.segment",
}
_RANGE: Final = re.compile(r"^bytes=(\d*)-(\d*)$")


def prefix_of(storage_path: str) -> str:
    """The key prefix a file's stored render lives under (ends in ``/``)."""
    return f"{storage_path}{playback_constants.PLAYBACK_PRE_RENDER_SUFFIX}/"


def playlist_key(storage_path: str) -> str:
    """The stored playlist's key: the value of ``media_file.playback_path``."""
    return f"{prefix_of(storage_path)}{playback_constants.PLAYBACK_PRE_RENDER_PLAYLIST}"


def is_stored_render(playback_path: str | None) -> bool:
    """Whether ``playback_path`` names a stored render (rather than a single legacy object)."""
    return bool(playback_path) and str(playback_path).endswith(_PLAYLIST_TAIL)


def content_type_of(key: str) -> str:
    """The MIME type a stored render's object is served with."""
    return _CONTENT_TYPES.get(key[key.rfind(".") :], "application/octet-stream")


def render_record(
    route: PlaybackRoute, max_height: int, audio_stream_index: int | None, segments: int
) -> dict[str, Any]:
    """What one stored render was made for (``playback_profile["render"]``)."""
    return {
        "route": route.value,
        "max_height": max_height,
        "audio_stream_index": audio_stream_index,
        "segments": segments,
    }


def fresh_segments(
    profile: dict[str, Any] | None,
    playback_path: str | None,
    *,
    route: PlaybackRoute,
    max_height: int,
    audio_stream_index: int | None,
) -> int | None:
    """The segment count of the stored render when it is what a viewer would get now. Pure.

    ``None`` when there is no stored render, or it was made for another route or track, or (a
    transcode only: a copied picture and an audio rendition have no height) another
    ``max_height``, or it carries no record.
    """
    if not is_stored_render(playback_path):
        return None
    record = (profile or {}).get(RENDER_KEY)
    if not isinstance(record, dict):
        return None
    if record.get("route") != route.value:
        return None
    if record.get("audio_stream_index") != audio_stream_index:
        return None
    if route is PlaybackRoute.HLS_VIDEO and record.get("max_height") != max_height:
        return None
    segments = record.get("segments")
    return segments if isinstance(segments, int) and segments > 0 else None


@dataclass(frozen=True)
class StoredPart:
    """One object of a stored render, opened for a response."""

    chunks: Iterator[bytes]
    status_code: int
    headers: dict[str, str]


def _byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """``(offset, length)`` of a single ``Range`` the object can satisfy; ``None``: send it whole.

    A server may ignore a ``Range`` it does not serve (RFC 9110 section 14.2), so a malformed or
    unsatisfiable one gets the whole object rather than an error.
    """
    match = _RANGE.match(header or "")
    if match is None or size <= 0:
        return None
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    elif last:
        start, end = max(size - int(last), 0), size - 1
    else:
        return None
    if start >= size or end < start:
        return None
    return start, end - start + 1


def open_part(storage_path: str, part: str, range_header: str | None) -> StoredPart | None:
    """Open ``part`` (``main.m3u8``, ``init.mp4``, ``seg/<n>.m4s``) of the file's stored render.

    Runs blocking storage calls: call it from a thread. ``None`` when the object is absent (the
    render was retired or the file deleted since the token was minted).

    Raises:
        StorageError: Object storage could not be read.
    """
    key = f"{prefix_of(storage_path)}{part}"
    try:
        size = objects_minio_service.object_exists_and_size(key)
    except errors_minio_service.STORAGE_UNAVAILABLE_ERRORS as exc:
        raise errors_minio_service.storage_failure("reading a stored render", exc) from exc
    if size is None:
        return None
    span = _byte_range(range_header, size)
    offset, length = span or (0, size)
    headers = {
        "content-type": content_type_of(key),
        "content-length": str(length),
        "accept-ranges": "bytes",
    }
    if span is not None:
        headers["content-range"] = f"bytes {offset}-{offset + length - 1}/{size}"
    try:
        chunks = objects_minio_service.open_object_stream(key, offset=offset, length=length)
    except FileNotFoundError:
        return None
    return StoredPart(chunks, 206 if span is not None else 200, headers)


def delete_playback_artifact(playback_path: str) -> RemovalResult:
    """Delete what ``media_file.playback_path`` points at: a stored render's whole prefix, or one object."""
    if is_stored_render(playback_path):
        return objects_minio_service.delete_prefix(
            playback_path[: -len(playback_constants.PLAYBACK_PRE_RENDER_PLAYLIST)]
        )
    return objects_minio_service.delete_file(playback_path)

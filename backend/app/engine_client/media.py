"""The backend's calls to the engine's ``MediaService``: probe, thumbnail, playback rendition.

Since v0.8.0 the engine is the only process that runs ffmpeg on an uploaded file (decision record
DR-4: the pinned ffmpeg CLI in a sandboxed child, ``engine/crates/ot-engine-audio/src/ffmpeg``).
This module only sends a source and reads the answer back; nothing in the backend decodes.

* **Sources.** A presigned MinIO URL (``presigned_source``); its host must be in the engine's
  ``decode.allowed_hosts``. The engine reads it with ranged GETs and pipes it to the child.
* **Two failure kinds, kept apart** (as ``engine_client.text``). :class:`MediaUnavailableError`
  means no engine could run the operation at all (none registered, unreachable, the feature not
  advertised). Any other failure of a call that was sent is the typed ``errors.EngineError``;
  a broken file is ``EngineMediaError`` with its fixed ``user_message``.
* The call goes over the process's one ``EngineClient`` (``client.get_client``), which checks the
  contract and stamps ``required_features``.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import BinaryIO
from typing import Final

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.client import engine_registered
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EngineInternalError
from app.engine_client.errors import EnginePreconditionError

FEATURE_PROBE: Final = "media.probe"
FEATURE_THUMBNAIL: Final = "media.thumbnail"
FEATURE_RENDITION: Final = "media.rendition"


class MediaUnavailableError(EnginePreconditionError):
    """No engine can run this media operation; nothing was examined."""


@dataclass(frozen=True)
class ProbedStream:
    """One stream of a probed recording."""

    kind: str
    codec: str
    sample_rate: int | None
    channels: int | None


@dataclass(frozen=True)
class ProbedMedia:
    """The container header the engine read (ffprobe's ``format`` and ``streams``)."""

    format_name: str
    major_brand: str | None
    duration: float | None
    streams: tuple[ProbedStream, ...]


@dataclass(frozen=True)
class ThumbnailSettings:
    """What the thumbnail filter chain uses (``core.constants`` ``THUMBNAIL_*``)."""

    seek_s: float
    sample_fps: int
    candidate_frames: int
    black_percent: int
    max_dimension: int
    quality: int


_KINDS: Final[dict[int, str]] = {
    pb.MEDIA_STREAM_KIND_AUDIO: "audio",
    pb.MEDIA_STREAM_KIND_VIDEO: "video",
    pb.MEDIA_STREAM_KIND_SUBTITLE: "subtitle",
}


def presigned_source(url: str) -> pb.Source:
    """A ``Source`` the engine reads by ranged GETs from a presigned URL."""
    return pb.Source(presigned_url=url)


def require(feature: str) -> None:
    """Raise :class:`MediaUnavailableError` unless an engine serves ``feature``.

    Raises:
        MediaUnavailableError: No engine, an unreachable one, or the feature not served.
    """
    if not engine_registered():
        raise MediaUnavailableError(
            "no engine is registered on this deployment", status="FAILED_PRECONDITION"
        )
    try:
        features = get_client().capacity()
    except EngineError as exc:
        raise MediaUnavailableError(
            f"the engine could not be reached: {exc}", status=exc.status, reason=exc.reason
        ) from exc
    if feature not in features:
        raise MediaUnavailableError(
            f"the engine does not serve {feature}", status="FAILED_PRECONDITION"
        )


def _call[Req, Reply](send: Callable[..., Reply], request: Req, timeout_s: float) -> Reply:
    try:
        return send(request, timeout_s=timeout_s)
    except EngineFeatureMissingError as exc:
        raise MediaUnavailableError(str(exc), status=exc.status, reason=exc.reason) from exc


def probe(source: pb.Source, *, timeout_s: float) -> ProbedMedia:
    """The container header of the media (``MediaService.Probe``).

    Raises:
        MediaUnavailableError: No engine serves ``media.probe``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file.
    """
    require(FEATURE_PROBE)
    reply = _call(get_client().media_probe, pb.ProbeRequest(source=source), timeout_s)
    return probed_media(reply)


def probed_media(reply: pb.ProbeResponse) -> ProbedMedia:
    """The :class:`ProbedMedia` of a ``ProbeResponse``. Pure."""
    return ProbedMedia(
        format_name=reply.format_name,
        major_brand=reply.major_brand if reply.HasField("major_brand") else None,
        duration=reply.duration_s if reply.HasField("duration_s") else None,
        streams=tuple(
            ProbedStream(
                kind=_KINDS.get(s.kind, "data"),
                codec=s.codec,
                sample_rate=s.sample_rate if s.HasField("sample_rate") else None,
                channels=s.channels if s.HasField("channels") else None,
            )
            for s in reply.streams
        ),
    )


def thumbnail(source: pb.Source, settings: ThumbnailSettings, *, timeout_s: float) -> bytes | None:
    """One WebP thumbnail (``MediaService.Thumbnail``); ``None`` when the media has no frame.

    Raises:
        MediaUnavailableError: No engine serves ``media.thumbnail``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file.
    """
    require(FEATURE_THUMBNAIL)
    request = pb.ThumbnailRequest(
        source=source,
        seek_s=settings.seek_s,
        sample_fps=settings.sample_fps,
        candidate_frames=settings.candidate_frames,
        black_percent=settings.black_percent,
        max_dimension=settings.max_dimension,
        quality=settings.quality,
    )
    reply = _call(get_client().media_thumbnail, request, timeout_s)
    return reply.webp or None


def render_rendition(
    source: pb.Source,
    out: BinaryIO,
    *,
    audio_stream_index: int | None,
    bitrate_kbps: int,
    timeout_s: float,
) -> int:
    """Write an AAC/M4A playback rendition to ``out`` (``MediaService.Render``); its size in bytes.

    The size and SHA-256 the engine reports on the last chunk are checked against what arrived.

    Raises:
        MediaUnavailableError: No engine serves ``media.rendition``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file;
            ``EngineInternalError`` for a stream that ended early or does not match its digest.
    """
    require(FEATURE_RENDITION)
    request = pb.RenderRequest(source=source, bitrate_kbps=bitrate_kbps)
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    digest = hashlib.sha256()
    written = 0
    for chunk in _call(get_client().media_render, request, timeout_s):
        if chunk.last:
            if chunk.bytes != written or chunk.sha256 != digest.hexdigest():
                raise EngineInternalError(
                    "the rendition stream does not match its digest", status="INTERNAL"
                )
            return written
        out.write(chunk.data)
        digest.update(chunk.data)
        written += len(chunk.data)
    raise EngineInternalError("the rendition stream ended before its last chunk", status="INTERNAL")

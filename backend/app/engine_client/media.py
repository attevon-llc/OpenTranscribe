"""The backend's calls to the engine's ``MediaService``.

The operations are probe, thumbnail, WAV, audio export, subtitle mux, stitch and waveform.

Since v0.8.0 the engine is the only process that runs ffmpeg on an uploaded file (decision record
DR-4: the pinned ffmpeg CLI in a sandboxed child, ``engine/crates/ot-engine-audio/src/ffmpeg``).
This module only sends a source and reads the answer back; nothing in the backend decodes.

* **Sources.** A presigned MinIO URL (``presigned_source``); its host must be in the engine's
  ``decode.allowed_hosts``. The engine reads it with ranged GETs and pipes it to the child. A file
  on the shared scratch volume (``scratch_source``) is read in place; a stitch takes only those.
* **Two failure kinds, kept apart** (as ``engine_client.text``). :class:`MediaUnavailableError`
  means no engine could run the operation at all (none registered, unreachable, the feature not
  advertised). Any other failure of a call that was sent is the typed ``errors.EngineError``;
  a broken file is ``EngineMediaError`` with its fixed ``user_message``.
* The call goes over the process's one ``EngineClient`` (``client.get_client``), which checks the
  contract and stamps ``required_features``.
"""

from __future__ import annotations

from collections.abc import Callable
from collections.abc import Iterable
from collections.abc import Mapping
from dataclasses import dataclass
from dataclasses import field
from typing import Any
from typing import BinaryIO
from typing import Final

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.chunked import receive_chunks
from app.engine_client.chunked import write_chunks
from app.engine_client.client import engine_registered
from app.engine_client.client import get_client
from app.engine_client.errors import EngineError
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EnginePreconditionError
from app.services.storage.minio_service import get_internal_presigned_url

#: How long the URL of an object source stays valid: a decode reads it for the whole job, and
#: the longest recordings take minutes to decode, not hours.
OBJECT_SOURCE_TTL_S: Final = 3600

FEATURE_PROBE: Final = "media.probe"
FEATURE_THUMBNAIL: Final = "media.thumbnail"
FEATURE_WAV: Final = "media.wav"
FEATURE_STITCH: Final = "media.stitch"
FEATURE_WAVEFORM: Final = "media.waveform"
FEATURE_AUDIO_EXPORT: Final = "media.audio_export"
#: An engine without it would read the FLAC format as ``original``, so it is asked for by name.
FEATURE_AUDIO_EXPORT_FLAC: Final = "media.audio_export.flac"
FEATURE_SUBTITLE_MUX: Final = "media.subtitle_mux"


_AUDIO_EXPORT_FORMATS: Final = {
    "mp3": pb.AUDIO_EXPORT_FORMAT_MP3,
    "wav": pb.AUDIO_EXPORT_FORMAT_WAV,
    "original": pb.AUDIO_EXPORT_FORMAT_ORIGINAL,
    "flac": pb.AUDIO_EXPORT_FORMAT_FLAC,
}
_SUBTITLE_CONTAINERS: Final = {
    "mp4": pb.SUBTITLE_CONTAINER_MP4,
    "mkv": pb.SUBTITLE_CONTAINER_MKV,
}


class MediaUnavailableError(EnginePreconditionError):
    """No engine can run this media operation; nothing was examined."""


@dataclass(frozen=True)
class ProbedStream:
    """One stream of a probed recording, as ffprobe's ``-show_streams`` described it."""

    kind: str
    codec: str
    sample_rate: int | None
    channels: int | None
    index: int = 0
    bits_per_sample: int | None = None
    width: int | None = None
    height: int | None = None
    frame_rate: float | None = None
    frame_count: int | None = None
    duration: float | None = None
    bit_rate: int | None = None
    is_default: bool = False
    tags: Mapping[str, str] = field(default_factory=dict)
    #: Pixel format of a video stream (``yuv420p10le``).
    pix_fmt: str | None = None
    #: The codec profile (``High``, ``Main 10``, ``LC``).
    profile: str | None = None
    #: The codec level of a video stream (``41``); ``None`` when ffprobe did not know it.
    level: int | None = None
    #: A still picture attached to the file (cover art), not a video track.
    is_attached_picture: bool = False
    #: The display aspect ratio of a video stream as the engine reduced it (``16:9``).
    display_aspect_ratio: str | None = None


@dataclass(frozen=True)
class ProbedMedia:
    """The container header the engine read (ffprobe's ``format`` and ``streams``)."""

    format_name: str
    major_brand: str | None
    duration: float | None
    streams: tuple[ProbedStream, ...]
    format_long_name: str | None = None
    bit_rate: int | None = None
    tags: Mapping[str, str] = field(default_factory=dict)

    def first(self, kind: str) -> ProbedStream | None:
        """The first stream of ``kind`` (``audio``, ``video``, ``subtitle``), in container order."""
        return next((s for s in self.streams if s.kind == kind), None)


@dataclass(frozen=True)
class Waveform:
    """The stored waveform peaks of one audio track (``MediaService.Waveform``).

    ``peaks`` is keyed ``small`` / ``medium`` / ``large``, as a job result's waveform; each
    value carries ``data`` (0 to 255), ``samples``, ``duration`` and ``sample_rate``.
    """

    peaks: Mapping[str, Mapping[str, Any]]
    duration: float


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


def object_source(key: str, *, bucket: str | None = None) -> pb.Source:
    """A ``Source`` for a stored object: a short-lived internal presigned URL of it.

    The engine does not read the object store itself (``pb.S3Object`` needs credentials the
    engine server is not given; it answers ``unavailable: source unavailable``), so every call
    that names a stored recording sends this instead.

    Args:
        key: The object key (the file's ``storage_path``).
        bucket: The bucket; the media bucket when ``None``.
    """
    return presigned_source(
        get_internal_presigned_url(key, expires=OBJECT_SOURCE_TTL_S, bucket_name=bucket)
    )


def scratch_source(path: str) -> pb.Source:
    """A ``Source`` the engine reads in place from the shared scratch volume."""
    return pb.Source(scratch_path=path)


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
        streams=tuple(_probed_stream(s) for s in reply.streams),
        format_long_name=reply.format_long_name if reply.HasField("format_long_name") else None,
        bit_rate=reply.bit_rate if reply.HasField("bit_rate") else None,
        tags=dict(reply.tags),
    )


def _probed_stream(s: pb.MediaStream) -> ProbedStream:
    return ProbedStream(
        kind=_KINDS.get(s.kind, "data"),
        codec=s.codec,
        sample_rate=s.sample_rate if s.HasField("sample_rate") else None,
        channels=s.channels if s.HasField("channels") else None,
        index=s.index,
        bits_per_sample=s.bits_per_sample if s.HasField("bits_per_sample") else None,
        width=s.width if s.HasField("width") else None,
        height=s.height if s.HasField("height") else None,
        frame_rate=s.frame_rate if s.HasField("frame_rate") else None,
        frame_count=s.frame_count if s.HasField("frame_count") else None,
        duration=s.duration_s if s.HasField("duration_s") else None,
        bit_rate=s.bit_rate if s.HasField("bit_rate") else None,
        is_default=s.is_default,
        tags=dict(s.tags),
        pix_fmt=s.pix_fmt if s.HasField("pix_fmt") else None,
        profile=s.profile if s.HasField("profile") else None,
        level=s.level if s.HasField("level") else None,
        is_attached_picture=s.is_attached_picture,
        display_aspect_ratio=(
            s.display_aspect_ratio if s.HasField("display_aspect_ratio") else None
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


def render_wav(
    source: pb.Source, out: BinaryIO, *, audio_stream_index: int | None, timeout_s: float
) -> int:
    """Write the audio track as a 16 kHz mono 16-bit WAV to ``out`` (``MediaService.Render``).

    The recording diarization and cloud providers read. A track the file lacks is an
    ``EngineMediaError`` with its fixed sentence, as every decode.

    Raises:
        MediaUnavailableError: No engine serves ``media.wav``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file;
            ``EngineInternalError`` for a stream that ended early or does not match its digest.
    """
    require(FEATURE_WAV)
    request = pb.RenderRequest(source=source, kind=pb.RENDER_KIND_WAV_16K_MONO)
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    return write_chunks(_call(get_client().media_render, request, timeout_s), out, what="WAV")


@dataclass(frozen=True)
class ExportedAudio:
    """An audio export the engine wrote: its size and the name and type it chose."""

    size: int
    extension: str
    content_type: str


def render_audio_export(
    source: pb.Source,
    out: BinaryIO,
    *,
    audio_format: str,
    audio_stream_index: int | None,
    timeout_s: float,
) -> ExportedAudio:
    """Write the audio track alone to ``out`` (``MediaService.Render``, an audio export).

    Args:
        source: Where the engine reads the media.
        out: Where the file is written.
        audio_format: ``mp3``, ``wav``, ``flac`` (lossless; needs ``media.audio_export.flac``) or
            ``original`` (the source codec copied into a matching container, MP3 when none matches).
        audio_stream_index: The track (``0:a:N``); ``None``: the first.
        timeout_s: The call's deadline.

    Returns:
        The size and the extension and MIME type the engine chose for the file.

    Raises:
        MediaUnavailableError: No engine serves ``media.audio_export`` (or, for ``flac``,
            ``media.audio_export.flac``).
        EngineMediaError: The file is broken or has no such audio track (its ``user_message`` is
            the no-audio sentence).
        EngineError: The call failed otherwise.
    """
    require(FEATURE_AUDIO_EXPORT)
    if audio_format == "flac":
        require(FEATURE_AUDIO_EXPORT_FLAC)
    request = pb.RenderRequest(
        source=source,
        kind=pb.RENDER_KIND_AUDIO_EXPORT,
        audio_format=_AUDIO_EXPORT_FORMATS[audio_format],
    )
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    last = receive_chunks(
        _call(get_client().media_render, request, timeout_s), out, what="audio export"
    )
    return ExportedAudio(
        size=int(last.bytes), extension=last.extension, content_type=last.content_type
    )


def render_subtitle_mux(
    source: pb.Source,
    subtitles: bytes,
    out: BinaryIO,
    *,
    container: str,
    timeout_s: float,
) -> int:
    """Write the video with the SRT text ``subtitles`` muxed in as a subtitle track to ``out``.

    Args:
        source: Where the engine reads the video.
        subtitles: SRT text, at most 16 MiB.
        out: Where the file is written.
        container: ``mp4`` (``mov_text`` track) or ``mkv`` (SRT track).
        timeout_s: The call's deadline.

    Returns:
        The size of the file.

    Raises:
        MediaUnavailableError: No engine serves ``media.subtitle_mux``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file.
    """
    require(FEATURE_SUBTITLE_MUX)
    request = pb.RenderRequest(
        source=source,
        kind=pb.RENDER_KIND_SUBTITLE_MUX,
        subtitle_container=_SUBTITLE_CONTAINERS[container],
        subtitles=subtitles,
    )
    return write_chunks(
        _call(get_client().media_render, request, timeout_s), out, what="subtitled video"
    )


def stitch(parts: Iterable[str], out: BinaryIO, *, extension: str, timeout_s: float) -> int:
    """Join the scratch files ``parts`` in order into ``out`` (``MediaService.Stitch``).

    Args:
        parts: Paths of the parts under the shared scratch volume, in playing order.
        out: Where the joined file is written.
        extension: Container of the result without the dot (``mp4``): the engine picks the
            muxer from it.
        timeout_s: The call's deadline.

    Returns:
        The size of the joined file.

    Raises:
        MediaUnavailableError: No engine serves ``media.stitch``.
        EngineError: As :func:`render_wav`.
    """
    require(FEATURE_STITCH)
    request = pb.StitchRequest(parts=[scratch_source(p) for p in parts], extension=extension)
    return write_chunks(
        _call(get_client().media_stitch, request, timeout_s), out, what="stitched file"
    )


def waveform(source: pb.Source, *, audio_stream_index: int | None, timeout_s: float) -> Waveform:
    """The stored waveform peaks of one audio track (``MediaService.Waveform``).

    Args:
        source: Where the engine reads the media.
        audio_stream_index: The track (``0:a:N``); ``None``: the first.
        timeout_s: The call's deadline.

    Raises:
        MediaUnavailableError: No engine serves ``media.waveform``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file.
    """
    require(FEATURE_WAVEFORM)
    request = pb.WaveformRequest(source=source)
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    reply = _call(get_client().media_waveform, request, timeout_s)
    return Waveform(
        peaks={
            name: {
                "data": list(peak.data),
                "samples": peak.samples,
                "duration": peak.duration,
                "sample_rate": peak.sample_rate,
            }
            for name, peak in reply.waveform.items()
        },
        duration=reply.audio_duration_s,
    )

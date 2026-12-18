"""The engine's probe (``Media.Probe``) as the metadata fields a media file keeps.

The engine runs ffprobe in its sandboxed child and returns the container header (format, tags,
duration and every stream); this module maps that onto the keys ``MediaFile.metadata_*`` holds.
Nothing here opens a media file or starts a process.
"""

from __future__ import annotations

import logging
import math
from typing import Any

from app.engine_client import media as engine_media
from app.engine_client.errors import EngineError
from app.services.media.geo_location import parse_iso6709
from app.services.media.metadata_extractor import parse_media_date

logger = logging.getLogger(__name__)

#: How long one probe may take. The engine reads a header by range requests; a container that
#: needs a seekable copy (an MP4 with its index last) is copied by the engine first.
PROBE_TIMEOUT_SECONDS = 120.0

#: The container's tag names (lower-cased) that carry a field ``get_important_metadata`` reads,
#: most specific first. ffprobe lower-cases MP4/MOV keys and prints Matroska and Vorbis keys as
#: written, so every key is compared lower-case.
_TAG_FIELDS: dict[str, tuple[str, ...]] = {
    "CreateDate": (
        "com.apple.quicktime.creationdate",
        "creation_time",
        "date",
        "creation_date",
        "year",
    ),
    "DeviceManufacturer": ("com.apple.quicktime.make", "make", "manufacturer"),
    "DeviceModel": ("com.apple.quicktime.model", "model"),
    "Software": ("com.apple.quicktime.software", "software", "encoder"),
    "Title": ("title",),
    "Artist": ("artist",),
    "Author": ("author", "album_artist"),
    "Comment": ("comment",),
    "Description": ("description", "synopsis"),
    "LongDescription": ("longdescription",),
    "Genre": ("genre",),
    "Copyright": ("copyright",),
}

#: The container tags (lower-cased) that hold an ISO 6709 place, most specific first:
#: QuickTime's own key (iPhone), then the ``location`` MP4 and 3GP muxers write.
_LOCATION_TAGS = ("com.apple.quicktime.location.iso6709", "location", "location-eng")

#: ``FileType`` (what the UI lists as the format) of a container, by ffprobe's ``format_name``.
_FILE_TYPES: dict[str, str] = {
    "wav": "WAV",
    "mp3": "MP3",
    "flac": "FLAC",
    "ogg": "OGG",
    "aiff": "AIFF",
    "avi": "AVI",
    "asf": "ASF",
    "flv": "FLV",
    "mpegts": "MPEG-TS",
    "mpeg": "MPEG",
    "ac3": "AC3",
    "aac": "AAC",
    "amr": "AMR",
    "matroska,webm": "MKV",
}

#: ISO-BMFF major brands that are not plain MP4.
_BRAND_TYPES: dict[str, str] = {
    "qt": "MOV",
    "m4a": "M4A",
    "m4v": "M4V",
    "3gp4": "3GP",
    "3gp5": "3GP",
}


def _plausible_date(text: str) -> str | None:
    """The date text unless it is a placeholder a muxer writes (the epoch, all zeros)."""
    try:
        parsed = parse_media_date(text)
    except ValueError:
        return None
    return text if parsed is not None and parsed.year > 1970 else None


def file_type_of(probed: engine_media.ProbedMedia) -> str | None:
    """The format name the file list shows: ``MP4``, ``M4A``, ``WAV``, ... Pure."""
    name = probed.format_name
    if name.startswith("mov,mp4"):
        brand = (probed.major_brand or "").strip().lower()
        return _BRAND_TYPES.get(brand, "MP4")
    if name in _FILE_TYPES:
        return _FILE_TYPES[name]
    return name.split(",")[0].upper() or None


def _first_tag(tags: dict[str, str], names: tuple[str, ...]) -> str | None:
    for name in names:
        value = tags.get(name)
        if value and value.strip():
            return value.strip()
    return None


def _tag_fields(probed: engine_media.ProbedMedia) -> dict[str, Any]:
    lowered = {k.lower(): v for k, v in probed.tags.items()}
    out: dict[str, Any] = {}
    for field_name, names in _TAG_FIELDS.items():
        value = _first_tag(lowered, names)
        if field_name == "CreateDate" and value is not None:
            value = _plausible_date(value)
        if value:
            out[field_name] = value
    return out


def _location_fields(probed: engine_media.ProbedMedia) -> dict[str, Any]:
    """``GPSLatitude`` / ``GPSLongitude`` (the keys exiftool gave) from the container's place tag."""
    lowered = {k.lower(): v for k, v in probed.tags.items()}
    for name in _LOCATION_TAGS:
        place = parse_iso6709(lowered.get(name, ""))
        if place is not None:
            return {"GPSLatitude": place[0], "GPSLongitude": place[1]}
    return {}


def _video_fields(stream: engine_media.ProbedStream) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if stream.width:
        fields["ImageWidth"] = stream.width
    if stream.height:
        fields["ImageHeight"] = stream.height
    if stream.frame_rate is not None:
        fields["VideoFrameRate"] = stream.frame_rate
    if stream.codec:
        fields["VideoCodec"] = stream.codec
    if stream.frame_count:
        fields["FrameCount"] = stream.frame_count
    if stream.display_aspect_ratio:
        fields["AspectRatio"] = stream.display_aspect_ratio
    return fields


def _audio_fields(stream: engine_media.ProbedStream) -> dict[str, Any]:
    fields: dict[str, Any] = {}
    if stream.channels is not None:
        fields["AudioChannels"] = stream.channels
    if stream.sample_rate:
        fields["AudioSampleRate"] = stream.sample_rate
    if stream.bits_per_sample:
        fields["AudioBitsPerSample"] = stream.bits_per_sample
    if stream.codec:
        fields["AudioFormat"] = stream.codec
    return fields


def metadata_from_probe(probed: engine_media.ProbedMedia) -> dict[str, Any] | None:
    """The technical metadata of a probed container, keyed as ``get_important_metadata`` reads.

    The first video stream gives the picture fields, the first audio stream the sound fields
    (the real codec name claims ``AudioFormat``; the container's long name is the fallback of
    an audio-less container), the container's tags the dates, device and descriptive fields.
    Pure.

    Returns:
        The fields, or ``None`` when the probe held none.
    """
    out: dict[str, Any] = {}
    video = probed.first("video")
    audio = probed.first("audio")
    if video is not None:
        out.update(_video_fields(video))
    if audio is not None:
        out.update(_audio_fields(audio))
    if probed.duration is not None and math.isfinite(probed.duration):
        out["Duration"] = probed.duration
    if probed.format_name:
        out["VideoFormat"] = probed.format_name
        file_type = file_type_of(probed)
        if file_type:
            out["FileType"] = file_type
    if probed.format_long_name:
        out.setdefault("AudioFormat", probed.format_long_name)
    out.update(_tag_fields(probed))
    out.update(_location_fields(probed))
    return out or None


def probe_source(source_url: str) -> engine_media.ProbedMedia | None:
    """Probe the media behind a presigned URL in the engine (``Media.Probe``).

    Returns:
        The container header, or ``None`` when no engine answers or the file cannot be read:
        metadata is best effort and never fails the pipeline.
    """
    if not source_url:
        return None
    try:
        return engine_media.probe(
            engine_media.presigned_source(source_url), timeout_s=PROBE_TIMEOUT_SECONDS
        )
    except EngineError as exc:
        logger.warning("Media probe failed: %s", exc)
        return None


def container_duration(probed: engine_media.ProbedMedia) -> float | None:
    """The container's declared duration, when it is a positive finite number.

    This is the authoritative media length: the engine reads it from the container header
    itself, where an estimate from the first MP3 frame's bitrate would be wrong.
    """
    duration = probed.duration
    return duration if duration is not None and math.isfinite(duration) and duration > 0 else None


def technical_metadata(storage_path: str) -> dict[str, Any]:
    """The ``MediaFile`` technical fields of a staged object, probed in the engine by URL.

    The engine reads the object through a presigned URL, so nothing is downloaded. Metadata is
    optional: an object the engine cannot probe gives an empty dict.

    Args:
        storage_path: Object key of the staged media.
    """
    from app.services.media.metadata_extractor import get_important_metadata
    from app.services.storage.minio_service import get_internal_presigned_url

    probed = probe_source(get_internal_presigned_url(storage_path, expires=3600))
    raw = metadata_from_probe(probed) if probed is not None else None
    if not raw:
        logger.warning("No metadata extracted for %s", storage_path)
        return {}
    important = get_important_metadata(raw)
    return {
        "format": important.get("FileType"),
        "video_codec": important.get("VideoCodec"),
        "width": important.get("VideoWidth"),
        "height": important.get("VideoHeight"),
        "frame_rate": important.get("VideoFrameRate"),
        "audio_channels": important.get("AudioChannels"),
        "audio_sample_rate": important.get("AudioSampleRate"),
        "duration": important.get("Duration"),
    }

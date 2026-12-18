"""A media file's technical metadata on its ``MediaFile`` row.

``probe_metadata`` turns the engine's probe into the fields kept here; this module parses the
container's dates and sets the columns the UI shows. Nothing here opens a media file or starts a
process.
"""

from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING
from typing import Any

from app.core.enums import DurationSource

if TYPE_CHECKING:
    from app.models.media import MediaFile

logger = logging.getLogger(__name__)


# Invalid date patterns to reject (common in downloaded/processed videos)
_INVALID_DATE_PATTERNS = frozenset(
    [
        "0000:00:00 00:00:00",
        "0000-00-00 00:00:00",
        "1970:01:01 00:00:00",
        "1970-01-01T00:00:00",
        "0000:00:00",
        "0000-00-00",
        "1970:01:01",
        "1970-01-01",
    ]
)

# Common date format patterns in media metadata
_DATE_PATTERNS = [
    "%Y:%m:%d %H:%M:%S",  # ISO format: 2023:12:25 14:30:45
    "%Y:%m:%d %H:%M:%S%z",  # ISO with timezone: 2023:12:25 14:30:45+00:00
    "%Y-%m-%dT%H:%M:%S",  # Standard ISO: 2023-12-25T14:30:45
    "%Y-%m-%dT%H:%M:%SZ",  # ISO with timezone: 2023-12-25T14:30:45Z
    "%Y-%m-%dT%H:%M:%S%z",  # ISO with timezone: 2023-12-25T14:30:45+00:00
    "%Y:%m:%d",  # Date only: 2023:12:25
    "%Y-%m-%d",  # Date only: 2023-12-25
    "%Y",  # Year only (for MP3, etc.): 2023
]


def _parse_integer_date(date_int: int) -> datetime.datetime | None:
    """Parse integer YYYYMMDD format (common in YouTube/platform videos)."""
    try:
        date_str = str(date_int)
        if len(date_str) != 8:
            return None
        year = int(date_str[0:4])
        month = int(date_str[4:6])
        day = int(date_str[6:8])
        return datetime.datetime(year, month, day, tzinfo=datetime.UTC)
    except (ValueError, TypeError):
        return None


def _parse_with_patterns(date_str: str) -> datetime.datetime | None:
    """Try parsing date string against common media metadata patterns."""
    for pattern in _DATE_PATTERNS:
        try:
            # An aware parse keeps its own offset (normalised to UTC); a naive one is read as UTC.
            if "%z" in pattern:
                return datetime.datetime.strptime(date_str.strip(), pattern).astimezone(
                    datetime.UTC
                )
            return datetime.datetime.strptime(date_str.strip(), pattern).replace(
                tzinfo=datetime.UTC
            )
        except ValueError:
            continue
    return None


def _parse_quicktime_format(date_str: str) -> datetime.datetime | None:
    """Fallback parser for QuickTime format dates."""
    try:
        if ":" not in date_str or len(date_str) < 10:
            return None
        create_date_str = date_str
        if len(create_date_str) <= 19:  # No timezone
            create_date_str = create_date_str.replace(":", "-", 2) + "+00:00"
        return datetime.datetime.fromisoformat(create_date_str)
    except (ValueError, TypeError):
        return None


def parse_media_date(date_str: str) -> datetime.datetime | None:
    """Parse various date formats commonly found in media file metadata.

    Args:
        date_str: Date string from metadata (can also be an integer for YYYYMMDD format)

    Returns:
        Parsed datetime object or None if parsing fails
    """
    if not date_str:
        return None

    # Handle integer YYYYMMDD format
    if isinstance(date_str, int):
        return _parse_integer_date(date_str)

    if not isinstance(date_str, str):
        return None

    # Reject obviously invalid dates
    if date_str.strip() in _INVALID_DATE_PATTERNS:
        return None

    # Try common date patterns
    result = _parse_with_patterns(date_str)
    if result:
        return result

    # Fallback: try QuickTime format
    result = _parse_quicktime_format(date_str)
    if result:
        return result

    raise ValueError(f"Unable to parse date format: {date_str}")


#: The fields kept in ``metadata_important``: each is read from the first of its keys that
#: ``metadata_from_probe`` wrote.
_IMPORTANT_FIELDS: dict[str, tuple[str, ...]] = {
    "FileType": ("FileType",),
    "VideoFormat": ("VideoFormat",),
    "Duration": ("Duration",),
    "FrameCount": ("FrameCount",),
    "VideoFrameRate": ("VideoFrameRate", "FrameRate"),
    "VideoWidth": ("VideoWidth", "ImageWidth"),
    "VideoHeight": ("VideoHeight", "ImageHeight"),
    "VideoCodec": ("VideoCodec",),
    "AspectRatio": ("AspectRatio",),
    "AudioFormat": ("AudioFormat",),
    "AudioChannels": ("AudioChannels",),
    "AudioSampleRate": ("AudioSampleRate",),
    "AudioBitsPerSample": ("AudioBitsPerSample",),
    "CreateDate": ("CreateDate", "DateTimeOriginal"),
    "ModifyDate": ("ModifyDate",),
    "DateTimeOriginal": ("DateTimeOriginal",),
    "DeviceManufacturer": ("DeviceManufacturer",),
    "DeviceModel": ("DeviceModel",),
    "Software": ("Software",),
    "Title": ("Title",),
    "Artist": ("Artist",),
    "Author": ("Author",),
    "Comment": ("Comment",),
    "Description": ("Description",),
    "LongDescription": ("LongDescription",),
    "GPSLatitude": ("GPSLatitude",),
    "GPSLongitude": ("GPSLongitude",),
}


def get_important_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    """Extract important metadata fields from the full metadata.

    Args:
        metadata: Dictionary of all metadata (``metadata_from_probe``)

    Returns:
        Dictionary of important metadata fields
    """
    important_fields: dict[str, Any] = {}
    for field_name, possible_keys in _IMPORTANT_FIELDS.items():
        for key in possible_keys:
            if metadata.get(key) is not None:
                important_fields[field_name] = metadata[key]
                break

    # Descriptive tags worth keeping whatever their key.
    important_fields.update(
        {
            key: value
            for key, value in metadata.items()
            if any(term in key.lower() for term in ("creator", "copyright", "language", "genre"))
        }
    )

    return important_fields


def _set_video_metadata(media_file: MediaFile, important_metadata: dict[str, Any]) -> None:
    """Set video-specific metadata fields on media_file."""
    media_file.resolution_width = important_metadata.get("VideoWidth") or important_metadata.get(
        "ImageWidth"
    )
    media_file.resolution_height = important_metadata.get("VideoHeight") or important_metadata.get(
        "ImageHeight"
    )
    media_file.frame_rate = important_metadata.get("VideoFrameRate") or important_metadata.get(
        "FrameRate"
    )
    media_file.codec = important_metadata.get("VideoCodec") or important_metadata.get(
        "CompressorID"
    )
    media_file.frame_count = important_metadata.get("FrameCount")
    if important_metadata.get("AspectRatio"):
        media_file.aspect_ratio = important_metadata.get("AspectRatio")


def _set_audio_metadata(media_file: MediaFile, important_metadata: dict[str, Any]) -> None:
    """Set audio-specific metadata fields on media_file."""
    media_file.audio_channels = important_metadata.get("AudioChannels")
    media_file.audio_sample_rate = important_metadata.get("AudioSampleRate")
    media_file.audio_bit_depth = important_metadata.get("AudioBitsPerSample")


def _set_duration(media_file: MediaFile, important_metadata: dict[str, Any]) -> None:
    """Parse and set duration from metadata. The container's claim (issue #969)."""
    duration = important_metadata.get("Duration")
    if not duration:
        return
    try:
        media_file.duration = float(duration)
        media_file.duration_source = DurationSource.CONTAINER.value
    except (ValueError, TypeError):
        logger.warning(f"Could not parse duration: {duration}")


def _try_parse_creation_date_from_fields(
    media_file: MediaFile, important_metadata: dict[str, Any]
) -> None:
    """Try to parse creation date from metadata fields."""
    creation_date_fields = ["CreateDate", "DateTimeOriginal", "ModifyDate"]
    for field_name in creation_date_fields:
        field_value = important_metadata.get(field_name)
        if not field_value or media_file.creation_date is not None:
            continue
        try:
            parsed_date = parse_media_date(field_value)
            if parsed_date:
                media_file.creation_date = parsed_date
                logger.info(f"Successfully parsed creation date from {field_name}: {parsed_date}")
                return
        except (ValueError, TypeError) as e:
            logger.warning(f"Could not parse {field_name}: {field_value} - {e}")


def _set_modification_date(media_file: MediaFile, important_metadata: dict[str, Any]) -> None:
    """Parse and set modification date from metadata."""
    modify_date = important_metadata.get("ModifyDate")
    if not modify_date:
        return
    try:
        media_file.last_modified_date = parse_media_date(modify_date)
    except (ValueError, TypeError) as e:
        logger.warning(f"Could not parse modification date: {modify_date} - {e}")


def _set_content_info(media_file: MediaFile, important_metadata: dict[str, Any]) -> None:
    """Set device and content information fields."""
    media_file.device_make = important_metadata.get("DeviceManufacturer")
    media_file.device_model = important_metadata.get("DeviceModel")
    media_file.title = important_metadata.get("Title")
    media_file.author = important_metadata.get("Author") or important_metadata.get("Artist")
    media_file.description = (
        important_metadata.get("Description")
        or important_metadata.get("Comment")
        or important_metadata.get("LongDescription")
    )


def update_media_file_metadata(
    media_file: MediaFile, extracted_metadata: dict[str, Any], content_type: str
) -> None:
    """Update a MediaFile object with extracted metadata.

    Args:
        media_file: SQLAlchemy MediaFile object
        extracted_metadata: The probe's fields (``metadata_from_probe``)
        content_type: MIME type of the file
    """
    important_metadata = get_important_metadata(extracted_metadata)

    # Store metadata
    media_file.metadata_raw = extracted_metadata
    media_file.metadata_important = important_metadata

    media_file.media_format = important_metadata.get("FileType")

    # Video/image specific metadata
    if content_type.startswith(("video/", "image/")):
        _set_video_metadata(media_file, important_metadata)

    # Audio specific metadata
    if content_type.startswith(("audio/", "video/")):
        _set_audio_metadata(media_file, important_metadata)

    # Duration
    _set_duration(media_file, important_metadata)

    # Creation date — the CONTAINER's claim, and nothing else.
    #
    # This used to end in a two-step fallback: filesystem mtime, then ``upload_time``.
    # Both are gone, and their removal is the point rather than a tidy-up. They recorded
    # no provenance, so a ``creation_date`` copied from ``upload_time`` was
    # indistinguishable from one read out of the file — and every date-scoped answer in
    # the product then treated the upload date as the recording date, confidently. mtime
    # is worse than it looks too: on an uploaded file it is when the *copy* was made.
    #
    # The fallbacks are not lost, they are promoted: "no source knew" is now an explicit
    # ``recorded_date_source`` (``none``), and the chat coverage block says so out loud
    # instead of presenting a substitute as a fact. See
    # ``services/ingest_artifacts/recorded_date.py``. NULL here now means exactly what it
    # says — the container did not tell us.
    _try_parse_creation_date_from_fields(media_file, important_metadata)

    # Modification date
    _set_modification_date(media_file, important_metadata)

    # Device and content information
    _set_content_info(media_file, important_metadata)

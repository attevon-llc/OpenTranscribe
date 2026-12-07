"""The backend's call to ``MediaService.Redact``: a copy of a recording with intervals silenced.

The engine decodes the chosen audio track, applies the mute or the tone inside the intervals the
caller computed (``services/redaction/audio_mask.py``), re-encodes AAC and, for a video, copies
the first video stream untouched. The copy comes back as a stream of chunks, which this module
writes to the file the caller names; nothing in the backend decodes or encodes.
"""

from __future__ import annotations

from typing import BinaryIO
from typing import Final

from app.core import redaction_defaults
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.chunked import write_chunks
from app.engine_client.client import get_client
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.media import MediaUnavailableError
from app.engine_client.media import require

FEATURE_REDACT: Final = "media.redact"

_STYLES: Final = {
    "mute": pb.REDACT_STYLE_MUTE,
    "tone": pb.REDACT_STYLE_TONE,
}


def redact_media(
    source: pb.Source,
    out: BinaryIO,
    *,
    intervals: list[tuple[float, float]],
    style: str,
    audio_stream_index: int | None,
    copy_video: bool,
    bitrate_kbps: int,
    timeout_s: float,
) -> int:
    """Write the redacted copy to ``out`` (``MediaService.Redact``); its size in bytes.

    Args:
        source: Where the engine reads the original.
        out: Where the copy is written.
        intervals: Seconds to silence, already padded and merged.
        style: ``mute`` or ``tone``.
        audio_stream_index: The transcribed audio track; ``None`` for the first.
        copy_video: Keep the first video stream (an MP4); otherwise an M4A of the audio alone.
        bitrate_kbps: AAC bitrate.
        timeout_s: Deadline of the whole call.

    Raises:
        MediaUnavailableError: No engine serves ``media.redact``.
        EngineError: The call failed; ``EngineMediaError`` for a broken file;
            ``EngineInternalError`` for a stream that ended early or does not match its digest.
        KeyError: ``style`` is not a known style.
    """
    require(FEATURE_REDACT)
    request = pb.RedactRequest(
        source=source,
        intervals=[pb.TimeSpan(start_s=start, end_s=end) for start, end in intervals],
        style=_STYLES[style],
        fade_ms=redaction_defaults.AUDIO_MASK_FADE_MS,
        bitrate_kbps=bitrate_kbps,
        copy_video=copy_video,
    )
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    try:
        chunks = get_client().media_redact(request, timeout_s=timeout_s)
        return write_chunks(chunks, out, what="redacted copy")
    except EngineFeatureMissingError as exc:
        raise MediaUnavailableError(str(exc), status=exc.status, reason=exc.reason) from exc

"""Re-time the words of one edited segment through the engine's ``MediaService.Align``.

The engine advertises it as feature ``media.align``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from app.core.config import settings
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.client import get_client
from app.engine_client.embed import Priority

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AlignedWord:
    """One whitespace token of the new text with its times, seconds on the recording."""

    word: str
    start: float
    end: float


def align_span(
    *,
    key: str,
    audio_stream_index: int | None,
    start_s: float,
    end_s: float,
    text: str,
    language: str,
    deadline_s: float,
) -> tuple[list[AlignedWord], str]:
    """Forced-align ``text`` against the audio of ``[start_s, end_s]`` of one stored recording.

    Args:
        key: Object key of the media (the file's ``storage_path``).
        audio_stream_index: The stream to decode; ``None`` for the default.
        start_s: Segment start, seconds on the recording.
        end_s: Segment end, seconds on the recording.
        text: The segment's new text.
        language: ISO 639-1 code selecting the alignment model.
        deadline_s: The gRPC deadline of the call.

    Returns:
        The words in order, and the engine's ``word_timing`` provenance.

    Raises:
        EngineFeatureMissingError: The engine does not serve ``media.align``; nothing was sent.
        EngineError: The call failed (typed by its status).
    """
    request = pb.AlignRequest(
        source=pb.Source(s3=pb.S3Object(bucket=settings.MEDIA_BUCKET_NAME, key=key)),
        span=pb.TimeSpan(start_s=start_s, end_s=end_s),
        text=text,
        language=language,
        priority=pb.Priority.Name(int(Priority.INTERACTIVE)),
    )
    if audio_stream_index is not None:
        request.audio_stream_index = audio_stream_index
    reply = get_client().align(request, timeout_s=deadline_s)
    words = [AlignedWord(w.word, w.start_s, w.end_s) for w in reply.words]
    return words, reply.provenance.word_timing

"""The 16 kHz mono WAV a consumer outside the engine reads, written by the engine.

ot-engine decodes every recording itself (``Media.Render``, kind ``WAV_16K_MONO``): the cloud
providers and the post stages that take a file path get this WAV, and nothing in the backend runs
ffmpeg. A failure is the typed engine error; the file's fault carries the fixed sentence the user
sees (``EngineMediaError.user_message``).
"""

import logging
from pathlib import Path

from app.engine_client import media as engine_media
from app.engine_client.errors import EngineMediaError

logger = logging.getLogger(__name__)

#: How long the engine may take to decode one recording to a WAV.
WAV_TIMEOUT_SECONDS = 3600.0


def write_wav(source_url: str, output_path: str, *, audio_stream_index: int | None = None) -> None:
    """Have the engine decode the recording behind ``source_url`` to a WAV at ``output_path``.

    Args:
        source_url: A presigned URL of the stored original (its host is in the engine's
            ``decode.allowed_hosts``).
        output_path: Where the WAV is written.
        audio_stream_index: The audio track (``0:a:N``); ``None``: the first.

    Raises:
        ValueError: The file is not decodable (corrupt, no such track, DRM, empty); the message
            is the sentence the user sees.
        EngineError: The engine could not be asked or failed for its own reasons.
    """
    logger.info("Decoding audio to a 16 kHz WAV in the engine")
    try:
        with Path(output_path).open("wb") as out:
            engine_media.render_wav(
                engine_media.presigned_source(source_url),
                out,
                audio_stream_index=audio_stream_index,
                timeout_s=WAV_TIMEOUT_SECONDS,
            )
    except EngineMediaError as exc:
        raise ValueError(exc.user_message) from exc

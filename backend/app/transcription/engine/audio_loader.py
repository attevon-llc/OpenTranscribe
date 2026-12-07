"""The engine job's shared-volume WAV: removal once the run is finished."""

from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def cleanup_shared_volume_wav(wav_path: str | None) -> None:
    """Remove the temporary shared-volume WAV after Stage 3 completes."""
    if wav_path and os.path.exists(wav_path):
        try:
            os.unlink(wav_path)
            logger.debug(f"Removed shared-volume WAV: {wav_path}")
        except OSError:
            logger.debug("Could not remove shared-volume WAV %s", wav_path, exc_info=True)

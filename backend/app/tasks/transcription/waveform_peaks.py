"""Waveform peaks as the file row stores them, drawn by the engine (``Media.Waveform``).

The stored document is keyed ``waveform_<samples>`` and each entry carries ``data`` (0 to 255),
``samples``, ``duration`` and ``sample_rate``. The engine draws the peaks from its decoded audio,
for any file (a job's own result carries them too: ``stored_waveform_from_peaks``); nothing here
decodes audio.
"""

import logging
from collections.abc import Mapping
from typing import Any

from app.engine_client import media as engine_media
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.errors import EngineError

logger = logging.getLogger(__name__)

# Standard waveform resolutions for responsive design and device optimization
WAVEFORM_RESOLUTIONS = {
    "small": 500,  # Mobile phones, thumbnails, low-bandwidth
    "medium": 1000,  # Desktop standard, tablets
    "large": 2000,  # High-DPI displays, detailed editing, large screens
}

#: How long the engine may take to decode one recording for its waveform.
WAVEFORM_TIMEOUT_SECONDS = 1800.0


def stored_waveform_from_peaks(peaks: Mapping[str, Mapping[str, Any]]) -> dict[str, Any] | None:
    """The engine's peaks (``small`` / ``medium`` / ``large``) in the stored waveform shape.

    A resolution whose length is not the one this deployment stores is dropped rather than shown
    stretched.

    Returns:
        The document, or ``None`` when no resolution is usable.
    """
    stored: dict[str, Any] = {}
    for name, samples in WAVEFORM_RESOLUTIONS.items():
        peak = peaks.get(name)
        if not peak or len(peak["data"]) != samples or peak["samples"] != samples:
            continue
        stored[f"waveform_{samples}"] = {
            "data": list(peak["data"]),
            "samples": samples,
            "duration": peak["duration"],
            "sample_rate": peak["sample_rate"],
        }
    return stored or None


def draw_waveform(source: pb.Source, *, audio_stream_index: int | None) -> dict[str, Any] | None:
    """Have the engine draw the stored waveform of one audio track.

    Args:
        source: Where the engine reads the media: a presigned URL of the original, or the WAV on
            the shared scratch volume.
        audio_stream_index: The track the user chose (``None``: the first).

    Returns:
        The stored document, or ``None`` when the engine could not draw one (logged: a missing
        waveform never fails the file).
    """
    try:
        drawn = engine_media.waveform(
            source, audio_stream_index=audio_stream_index, timeout_s=WAVEFORM_TIMEOUT_SECONDS
        )
    except EngineError as exc:
        logger.warning("The engine could not draw a waveform: %s", exc)
        return None
    return stored_waveform_from_peaks(drawn.peaks)

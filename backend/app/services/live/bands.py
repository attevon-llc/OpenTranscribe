"""The match bands of live speaker identification, in raw cosine (plan section 11.3, DV-15).

One home for the thresholds: the batch matcher's bands (``speaker_matching.thresholds``) shifted
by the ``LIVE_SPEAKER_BAND_*`` offsets. The engine keeps none of its own and receives these in the
first chunk of ``GetProfileCentroids``. Every number here is a raw cosine similarity; nothing is
converted to or from the OpenSearch ``cosinesimil`` score space (``utils.cosine_space``).
"""

from __future__ import annotations

from dataclasses import dataclass

import app.core.constants.live as live_constants
from app.services.speaker_matching.thresholds import ConfidenceLevel


@dataclass(frozen=True)
class LiveBandValues:
    """The bands and matcher parameters one session is sent (``LiveBands`` of the proto)."""

    high: float
    medium: float
    margin: float
    hysteresis: float
    hold_ticks: int
    min_evidence_s: float


def live_bands() -> LiveBandValues:
    """The bands for a session: batch thresholds plus the live offsets."""
    return LiveBandValues(
        high=ConfidenceLevel.HIGH + live_constants.LIVE_SPEAKER_BAND_HIGH_OFFSET,
        medium=ConfidenceLevel.MEDIUM + live_constants.LIVE_SPEAKER_BAND_MEDIUM_OFFSET,
        margin=live_constants.LIVE_SPEAKER_BAND_MARGIN,
        hysteresis=live_constants.LIVE_SPEAKER_BAND_HYSTERESIS,
        hold_ticks=live_constants.LIVE_SPEAKER_BAND_HOLD_TICKS,
        min_evidence_s=live_constants.LIVE_SPEAKER_BAND_MIN_EVIDENCE_S,
    )

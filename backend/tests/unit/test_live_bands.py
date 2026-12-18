"""The match bands a live session is sent (issue #69, no database).

Raw cosine, from the batch thresholds plus the live offsets; nothing is converted to or from the
OpenSearch score space (``test_cosine_conversion_discipline.py`` stays green).
"""

from __future__ import annotations

import pytest

import app.core.constants.live as live_constants
import app.core.constants.speaker_matching as speaker_matching_constants
from app.services.live import bands

pytestmark = pytest.mark.unit


def test_the_bands_are_raw_cosine_and_come_from_the_batch_thresholds():
    live = bands.live_bands()

    assert (
        live.high
        == speaker_matching_constants.SPEAKER_CONFIDENCE_HIGH
        + live_constants.LIVE_SPEAKER_BAND_HIGH_OFFSET
    )
    assert (
        live.medium
        == speaker_matching_constants.SPEAKER_CONFIDENCE_MEDIUM
        + live_constants.LIVE_SPEAKER_BAND_MEDIUM_OFFSET
    )
    assert -1.0 < live.medium < live.high <= 1.0


def test_the_matcher_parameters_equal_their_constants():
    live = bands.live_bands()

    assert (live.margin, live.hysteresis) == (
        live_constants.LIVE_SPEAKER_BAND_MARGIN,
        live_constants.LIVE_SPEAKER_BAND_HYSTERESIS,
    )
    assert live.hold_ticks == live_constants.LIVE_SPEAKER_BAND_HOLD_TICKS == 3
    assert live.min_evidence_s == live_constants.LIVE_SPEAKER_BAND_MIN_EVIDENCE_S > 0


def test_a_band_is_never_below_the_hysteresis_that_withdraws_it():
    live = bands.live_bands()

    assert live.medium - live.hysteresis > speaker_matching_constants.SPEAKER_CONFIDENCE_LOW

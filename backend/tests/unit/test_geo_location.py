"""``geo_location``: a container's ISO 6709 location tag as decimal degrees."""

from __future__ import annotations

import pytest

from app.tasks.transcription.geo_location import parse_iso6709


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # What an iPhone writes (com.apple.quicktime.location.ISO6709): decimal degrees, altitude.
        ("+37.3861-122.0839+012.345/", (37.3861, -122.0839)),
        # Android's and 3GP's ``location``: no altitude.
        ("+48.8584+002.2945/", (48.8584, 2.2945)),
        ("-33.8568+151.2153/", (-33.8568, 151.2153)),
        # Degrees and minutes (DDMM.MMM, DDDMM.MMM).
        ("+4851.504+00217.670/", (48.8584, 2.294500)),
        # Degrees, minutes and seconds (DDMMSS, DDDMMSS).
        ("-335124+1511255/", (-33.856667, 151.215278)),
        # No trailing slash, surrounding space.
        (" +37.3861-122.0839 ", (37.3861, -122.0839)),
    ],
)
def test_the_three_iso_6709_forms_give_decimal_degrees(text, expected) -> None:
    got = parse_iso6709(text)

    assert got is not None
    assert got == pytest.approx(expected, abs=1e-5)


@pytest.mark.parametrize(
    "text",
    [
        "",
        "Cupertino",
        "+37.3861",
        "+91.0000+000.0000/",  # latitude out of range
        "+10.0000+181.0000/",  # longitude out of range
        "+3761.000+00000.000/",  # 61 minutes
    ],
)
def test_a_value_that_is_not_a_place_is_no_location(text) -> None:
    assert parse_iso6709(text) is None

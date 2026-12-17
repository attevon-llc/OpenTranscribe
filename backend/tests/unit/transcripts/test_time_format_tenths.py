"""``format_timestamp_with_tenths`` never carries a rounded tenth past 59.9 (audit D6).

59.96 s used to print ``0:60.0``: rounding to one decimal carried the seconds field to 60. The
tenths are truncated, so a field is always below the one above it.
"""

from __future__ import annotations

import pytest

from app.utils.time_format import format_timestamp_with_tenths

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [
        (59.96, "0:59.9"),
        (119.99, "1:59.9"),
        (3599.97, "59:59.9"),
        (3599.95, "59:59.9"),
        (7199.99, "1:59:59.9"),
        (45.2, "0:45.2"),
        (0, "0:00.0"),
        (3930.0, "1:05:30.0"),
        (36000.25, "10:00:00.2"),
    ],
)
def test_the_seconds_field_stays_below_sixty(seconds, expected):
    assert format_timestamp_with_tenths(seconds) == expected

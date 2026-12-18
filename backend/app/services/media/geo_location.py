"""A container's location tag (ISO 6709) as decimal degrees."""

from __future__ import annotations

import re

#: ``±DD[.d]`` ``±DDD[.d]`` for the two coordinates, then an optional altitude and the ``/`` end.
_COORDINATES = re.compile(r"^([+-])(\d+(?:\.\d+)?)([+-])(\d+(?:\.\d+)?)(?:[+-]\d+(?:\.\d+)?)?/?$")


def _degrees(digits: str, degree_width: int) -> float | None:
    """One coordinate in degrees.

    The digits are ``DD``, ``DDMM`` or ``DDMMSS`` (``degree_width`` degree digits), with an
    optional fraction on the last field.
    """
    whole, _, fraction = digits.partition(".")
    extra = len(whole) - degree_width
    if extra not in (0, 2, 4):
        return None
    if extra == 0:
        return float(digits)
    degrees = int(whole[:degree_width])
    minutes_text = whole[degree_width : degree_width + 2]
    seconds_text = whole[degree_width + 2 :]
    if extra == 2:
        minutes = float(f"{minutes_text}.{fraction}" if fraction else minutes_text)
        seconds = 0.0
    else:
        minutes = float(minutes_text)
        seconds = float(f"{seconds_text}.{fraction}" if fraction else seconds_text)
    if minutes >= 60 or seconds >= 60:
        return None
    return degrees + minutes / 60 + seconds / 3600


def parse_iso6709(text: str) -> tuple[float, float] | None:
    """Latitude and longitude of an ISO 6709 string, or ``None`` when it names no place.

    Reads the three forms of the standard (``±DD.dddd±DDD.dddd``, ``±DDMM.mmm±DDDMM.mmm`` and
    ``±DDMMSS.ss±DDDMMSS.ss``) with or without an altitude and the closing ``/``.
    """
    match = _COORDINATES.match(text.strip())
    if match is None:
        return None
    lat_sign, lat_digits, lon_sign, lon_digits = match.groups()
    lat = _degrees(lat_digits, 2)
    lon = _degrees(lon_digits, 3)
    if lat is None or lon is None:
        return None
    lat = -lat if lat_sign == "-" else lat
    lon = -lon if lon_sign == "-" else lon
    if abs(lat) > 90 or abs(lon) > 180:
        return None
    return lat, lon

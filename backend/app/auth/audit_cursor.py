"""Opaque keyset cursor for the audit-log read path.

A cursor is the base64url of the JSON ``[timestamp_ms, event_id]`` sort values of the last event on
a page, fed back to OpenSearch as ``search_after``. Clients never build one; a token that does
not decode to exactly that shape is rejected before it reaches the query.
"""

from __future__ import annotations

import base64
import binascii
import json

MAX_CURSOR_CHARS = 256
_MAX_ID_CHARS = 128


class InvalidAuditCursorError(ValueError):
    """The cursor is not one this API issued."""


def encode_cursor(sort_values: list[int | str | None]) -> str:
    """Encode a hit's ``sort`` values as an unpadded base64url token."""
    raw = json.dumps(sort_values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(token: str) -> list[int | str | None]:
    """Return the ``[timestamp_ms, event_id]`` sort values, or raise ``InvalidAuditCursorError``."""
    if not token or len(token) > MAX_CURSOR_CHARS:
        raise InvalidAuditCursorError("cursor has an invalid length")
    try:
        value = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    except (binascii.Error, ValueError) as e:  # UnicodeDecodeError is a ValueError
        raise InvalidAuditCursorError("cursor is not valid") from e
    if not (
        isinstance(value, list)
        and len(value) == 2
        and isinstance(value[0], int)
        and not isinstance(value[0], bool)
        # A legacy event has no event_id, which OpenSearch reports as a null sort value.
        and (value[1] is None or (isinstance(value[1], str) and 0 < len(value[1]) <= _MAX_ID_CHARS))
    ):
        raise InvalidAuditCursorError("cursor is not valid")
    return value

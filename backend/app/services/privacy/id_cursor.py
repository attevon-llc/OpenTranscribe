"""The opaque page cursor of the privacy-rights lists: base64 of the last row's id (#1132).

Every list in the privacy package is keyset-paged newest first (``WHERE id < :after ORDER BY id
DESC LIMIT :n``; PostgreSQL docs, LIMIT and OFFSET: skipped OFFSET rows are still computed, so
OFFSET is never used). The id is internal, so the wire carries it encoded and a handler decodes it
once; an undecodable cursor is the caller's error (422), never a silent first page.
"""

from __future__ import annotations

import base64
import binascii

PAGE_LIMIT_DEFAULT = 50
PAGE_LIMIT_MAX = 100
_PREFIX = "id:"


class InvalidCursorError(ValueError):
    """The cursor is not one this module encoded."""


def encode_cursor(last_id: int) -> str:
    """The cursor that continues after the row ``last_id``."""
    return base64.urlsafe_b64encode(f"{_PREFIX}{last_id}".encode()).decode().rstrip("=")


def decode_cursor(cursor: str | None) -> int | None:
    """The id to continue after; None for the first page. :class:`InvalidCursorError` if bad."""
    if cursor is None or cursor == "":
        return None
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        raw = base64.urlsafe_b64decode(padded.encode()).decode()
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise InvalidCursorError("invalid cursor") from exc
    if not raw.startswith(_PREFIX) or not raw[len(_PREFIX) :].isdigit():
        raise InvalidCursorError("invalid cursor")
    value = int(raw[len(_PREFIX) :])
    if value <= 0:
        raise InvalidCursorError("invalid cursor")
    return value


def clamp_limit(limit: int | None) -> int:
    """A page size between 1 and :data:`PAGE_LIMIT_MAX` (default :data:`PAGE_LIMIT_DEFAULT`)."""
    if limit is None:
        return PAGE_LIMIT_DEFAULT
    return max(1, min(PAGE_LIMIT_MAX, limit))


def next_cursor(ids: list[int], limit: int) -> str | None:
    """The cursor after a page of ``ids`` (newest first), or None when it was the last page."""
    return encode_cursor(ids[-1]) if len(ids) == limit and ids else None

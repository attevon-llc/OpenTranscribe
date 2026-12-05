"""The opaque cursor of a point-in-time list (#1076 SQ-P, plan section 9.4).

A list that pages with ``search_after`` over a point in time (PIT) hands the client one token
per page. The token is versioned, base64url JSON, and signed:

    base64url( version byte | JSON {"pit", "after", "total", "b"} | HMAC-SHA256[:16] )

* the **version byte** lets a later format be told apart (and an old one refused) without
  guessing from the JSON;
* the **HMAC** (key derived from ``JWT_SECRET_KEY`` with a fixed label, so it is never the JWT
  key itself) makes any edit, truncation or forgery fail with :class:`InvalidCursorError`,
  which the endpoint answers with 400;
* ``b`` **binds** the cursor to the request that produced it (user, tenant, file, query): a
  cursor replayed on another query or file is refused rather than paging a different list
  from a meaningless position. Every page re-applies the caller's filters anyway, so a cursor
  never widens what the caller may read; the binding keeps the list coherent.

Docs: https://docs.opensearch.org/latest/search-plugins/searching-data/point-in-time/ ;
https://docs.opensearch.org/latest/search-plugins/searching-data/paginate/ (``search_after``);
Python ``hmac.compare_digest`` (constant-time comparison).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass

from app.core.config import settings

#: The token format. Bump it with a new encoder; old tokens then fail as invalid.
CURSOR_VERSION = 1
#: Longest token the endpoint accepts (a PIT id is a few hundred characters).
CURSOR_MAX_CHARS = 4096
_MAC_BYTES = 16
_KEY_LABEL = b"opentranscribe/search-cursor/v1|"


class InvalidCursorError(ValueError):
    """The cursor is malformed, tampered with, of another version, or for another request."""


@dataclass(frozen=True)
class ListCursor:
    """Where a point-in-time list continues: its PIT, the last sort values, its total."""

    pit_id: str
    after: tuple[float, int]
    total: int


def cursor_binding(user_id: int, organization_id: int | None, file_uuid: str, query: str) -> str:
    """A digest of the request a cursor belongs to; the cursor is refused on any other."""
    material = json.dumps([user_id, organization_id, file_uuid, query], separators=(",", ":"))
    return hashlib.sha256(material.encode()).hexdigest()[:32]


def _key() -> bytes:
    return hashlib.sha256(_KEY_LABEL + settings.JWT_SECRET_KEY.encode()).digest()


def _mac(raw: bytes) -> bytes:
    return hmac.new(_key(), raw, hashlib.sha256).digest()[:_MAC_BYTES]


def encode_cursor(cursor: ListCursor, binding: str) -> str:
    """The opaque token for ``cursor``, bound to the request ``binding`` names."""
    payload = {
        "pit": cursor.pit_id,
        "after": [cursor.after[0], cursor.after[1]],
        "total": cursor.total,
        "b": binding,
    }
    raw = bytes([CURSOR_VERSION]) + json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw + _mac(raw)).rstrip(b"=").decode("ascii")


def decode_cursor(token: str, binding: str) -> ListCursor:
    """The cursor ``token`` carries, checked against ``binding``.

    Raises:
        InvalidCursorError: anything but an untouched token this server issued for this
            request.
    """
    if not token or len(token) > CURSOR_MAX_CHARS:
        raise InvalidCursorError("cursor length")
    try:
        blob = base64.b64decode(token + "=" * (-len(token) % 4), altchars=b"-_", validate=True)
    except (binascii.Error, ValueError):
        raise InvalidCursorError("cursor encoding") from None
    raw, mac = blob[:-_MAC_BYTES], blob[-_MAC_BYTES:]
    if len(raw) < 2 or not hmac.compare_digest(mac, _mac(raw)):
        raise InvalidCursorError("cursor signature")
    if raw[0] != CURSOR_VERSION:
        raise InvalidCursorError("cursor version")
    try:
        data = json.loads(raw[1:])
    except ValueError:
        raise InvalidCursorError("cursor payload") from None
    return _validated(data, binding)


def _validated(data: object, binding: str) -> ListCursor:
    if not isinstance(data, dict) or data.get("b") != binding:
        raise InvalidCursorError("cursor binding")
    pit, after, total = data.get("pit"), data.get("after"), data.get("total")
    if not isinstance(pit, str) or not pit:
        raise InvalidCursorError("cursor pit")
    if (
        not isinstance(after, list)
        or len(after) != 2
        or not isinstance(after[0], int | float)
        or isinstance(after[0], bool)
        or not isinstance(after[1], int)
        or isinstance(after[1], bool)
    ):
        raise InvalidCursorError("cursor position")
    if not isinstance(total, int) or isinstance(total, bool) or total < 0:
        raise InvalidCursorError("cursor total")
    return ListCursor(pit_id=pit, after=(float(after[0]), after[1]), total=total)

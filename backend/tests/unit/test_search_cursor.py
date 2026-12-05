"""The point-in-time list cursor: opaque, versioned, signed and bound (#1076 SQ-P, plan 9.4)."""

from __future__ import annotations

import base64
import json

import pytest

from app.core.config import settings
from app.services.search import search_cursor as sc

pytestmark = [pytest.mark.unit]

BINDING = sc.cursor_binding(7, 3, "file-a", "budget")
CURSOR = sc.ListCursor(pit_id="pit-abc==", after=(12.5, 4), total=137)


def _blob(token: str) -> bytes:
    return base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))


def _token(blob: bytes) -> str:
    return base64.urlsafe_b64encode(blob).rstrip(b"=").decode()


def test_a_cursor_round_trips():
    assert sc.decode_cursor(sc.encode_cursor(CURSOR, BINDING), BINDING) == CURSOR


def test_the_token_is_versioned_base64_json():
    blob = _blob(sc.encode_cursor(CURSOR, BINDING))

    assert blob[0] == sc.CURSOR_VERSION
    payload = json.loads(blob[1:-16])
    assert payload["pit"] == "pit-abc==" and payload["after"] == [12.5, 4]


def test_an_edited_payload_is_refused():
    blob = bytearray(_blob(sc.encode_cursor(CURSOR, BINDING)))
    edited = bytes(blob).replace(b'"total":137', b'"total":999')
    assert edited != bytes(blob)

    with pytest.raises(sc.InvalidCursorError):
        sc.decode_cursor(_token(edited), BINDING)


def test_a_flipped_signature_byte_is_refused():
    blob = bytearray(_blob(sc.encode_cursor(CURSOR, BINDING)))
    blob[-1] ^= 0x01

    with pytest.raises(sc.InvalidCursorError):
        sc.decode_cursor(_token(bytes(blob)), BINDING)


def test_another_version_is_refused_even_when_signed():
    raw = bytes([sc.CURSOR_VERSION + 1]) + b'{"pit":"p","after":[1,2],"total":1,"b":"x"}'
    forged = _token(raw + sc._mac(raw))

    with pytest.raises(sc.InvalidCursorError, match="version"):
        sc.decode_cursor(forged, "x")


@pytest.mark.parametrize(
    "other",
    [
        (7, 3, "file-a", "forecast"),
        (7, 3, "file-b", "budget"),
        (8, 3, "file-a", "budget"),
        (7, None, "file-a", "budget"),
    ],
    ids=["query", "file", "user", "tenant"],
)
def test_a_cursor_is_refused_on_another_query_file_user_or_tenant(other):
    token = sc.encode_cursor(CURSOR, BINDING)

    with pytest.raises(sc.InvalidCursorError, match="binding"):
        sc.decode_cursor(token, sc.cursor_binding(*other))


def test_a_cursor_signed_with_another_key_is_refused(monkeypatch):
    token = sc.encode_cursor(CURSOR, BINDING)
    monkeypatch.setattr(settings, "JWT_SECRET_KEY", settings.JWT_SECRET_KEY + "-rotated")

    with pytest.raises(sc.InvalidCursorError, match="signature"):
        sc.decode_cursor(token, BINDING)


@pytest.mark.parametrize(
    "token",
    ["", "!!!not-base64!!!", "QUJD", "x" * (sc.CURSOR_MAX_CHARS + 1)],
    ids=["empty", "alphabet", "short", "long"],
)
def test_garbage_is_refused(token):
    with pytest.raises(sc.InvalidCursorError):
        sc.decode_cursor(token, BINDING)


@pytest.mark.parametrize(
    "payload",
    [
        {"pit": "", "after": [1, 2], "total": 1},
        {"pit": "p", "after": [1], "total": 1},
        {"pit": "p", "after": ["1", 2], "total": 1},
        {"pit": "p", "after": [1, 2.5], "total": 1},
        {"pit": "p", "after": [1, 2], "total": -1},
        {"pit": "p", "after": [True, 2], "total": 1},
    ],
)
def test_a_signed_but_malformed_payload_is_refused(payload):
    raw = bytes([sc.CURSOR_VERSION]) + json.dumps({**payload, "b": BINDING}).encode()

    with pytest.raises(sc.InvalidCursorError):
        sc.decode_cursor(_token(raw + sc._mac(raw)), BINDING)

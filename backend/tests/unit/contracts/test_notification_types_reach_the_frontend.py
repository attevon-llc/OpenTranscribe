"""Every backend ``NotificationType`` is a type the frontend knows (or routes).

A type the server sends and the client lists nowhere is dropped silently, so the backend enum is
checked against the two places the SPA enumerates types: ``NOTIFICATION_TYPES`` and the
``FRAME_ROUTES`` keys. The deliberate exceptions are written here, with the reason.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from app.core.enums import NotificationType

pytestmark = pytest.mark.unit

_SRC = Path(__file__).resolve().parents[4] / "frontend" / "src" / "lib"
_TYPES_TS = _SRC / "notifications" / "types.ts"
_ROUTES_TS = _SRC / "websocket" / "frameRouting.ts"

#: Types the server sends that no client surface handles, on purpose.
_NOT_HANDLED_BY_THE_CLIENT: dict[str, str] = {}


def _quoted_words(path: Path) -> set[str]:
    """Quoted words and bare object keys: ``'a'``, ``"a"`` and ``a: {``."""
    text = path.read_text(encoding="utf-8")
    return set(re.findall(r"""['"]([a-z][a-z_]+)['"]""", text)) | set(
        re.findall(r"^\s+([a-z][a-z_]+):\s*\{", text, flags=re.M)
    )


def test_every_backend_notification_type_is_known_to_the_client():
    known = _quoted_words(_TYPES_TS) | _quoted_words(_ROUTES_TS)
    missing = {
        member.value
        for member in NotificationType
        if member.value not in known and member.value not in _NOT_HANDLED_BY_THE_CLIENT
    }
    assert not missing, f"sent by the backend, listed by no client file: {sorted(missing)}"


def test_the_extraction_finds_known_types():
    assert "transcription_status" in _quoted_words(_TYPES_TS)
    assert "file_trashed" in _quoted_words(_ROUTES_TS) | _quoted_words(_TYPES_TS)

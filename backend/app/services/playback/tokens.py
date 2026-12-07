"""Signed path tokens for HLS playback URLs.

A ``<video>`` (or Safari's native HLS) cannot add an ``Authorization`` header, and the community
edition's cookie would force a credentialed CORS preflight on every segment. So the playlist URL
carries its own short-lived credential, the way a presigned storage URL does: the token is a path
segment, the playlist references ``init.mp4`` and ``seg/<n>.m4s`` relatively, and every request
inherits it (``docs/design/v080_media_playback_plan.md`` section 2).

Format: ``base64url(json payload) "." hex(hmac_sha256(key, payload)[:32])``, the key derived from
``settings.JWT_SECRET_KEY`` with the domain string ``opentranscribe/playback/v1`` (the pattern of
``subtitles._bulk_job_signature``). A token authorises nothing by itself: the proxy re-reads the
file's row on every request (``queries.access_row``), so a deleted, trashed, quarantined or
re-owned file stops playing before the token expires.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from dataclasses import dataclass

from app.core.config import settings

_DOMAIN = b"opentranscribe/playback/v1"
SOURCE_ENGINE = "engine"
SOURCE_STORED = "stored"
_SOURCES = frozenset({SOURCE_ENGINE, SOURCE_STORED})
_SIGNATURE_HEX = 32
#: A token is a path segment; anything longer is not one of ours.
MAX_TOKEN_CHARS = 1024


@dataclass(frozen=True)
class PlaybackToken:
    """What a verified token says. Not trusted for access: see ``queries.access_row``."""

    file_uuid: str
    #: The viewer the session was opened for (audit and logs only).
    user_id: int
    #: The file owner when the token was minted; a transfer ends the session.
    owner_id: int
    #: The tenant the file belonged to when the token was minted; ``None`` is personal.
    org_id: int | None
    session_id: str
    route: str
    audio_stream_index: int | None
    max_height: int
    expires_at: int
    #: Upper bound on valid segment numbers (the engine's own count is exact).
    segment_count: int
    #: ``playback.video_encoder`` when the session opened: a session the engine lost is
    #: registered again with the same choice.
    video_encoder: str = "cpu"
    #: Where the HLS objects come from: ``engine`` (an on-demand session) or ``stored`` (the
    #: file's stored pre-render, read from object storage; the engine is not asked).
    source: str = SOURCE_ENGINE


def _key() -> bytes:
    return hmac.new(settings.JWT_SECRET_KEY.encode(), _DOMAIN, hashlib.sha256).digest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _sign(payload: bytes) -> str:
    return hmac.new(_key(), payload, hashlib.sha256).hexdigest()[:_SIGNATURE_HEX]


def issue(token: PlaybackToken) -> str:
    """Encode and sign ``token``."""
    payload = json.dumps(
        {
            "f": token.file_uuid,
            "u": token.user_id,
            "w": token.owner_id,
            "o": token.org_id,
            "s": token.session_id,
            "m": token.route,
            "a": token.audio_stream_index,
            "h": token.max_height,
            "e": token.expires_at,
            "n": token.segment_count,
            "d": token.video_encoder,
            "r": token.source,
        },
        separators=(",", ":"),
    ).encode()
    return f"{_b64(payload)}.{_sign(payload)}"


def verify(raw: str, *, now: float | None = None) -> PlaybackToken | None:
    """The token ``raw`` carries, or ``None`` when it is forged, malformed or expired."""
    if not raw or len(raw) > MAX_TOKEN_CHARS or raw.count(".") != 1:
        return None
    body, _, signature = raw.partition(".")
    try:
        payload = _unb64(body)
    except (binascii.Error, ValueError):
        return None
    if not hmac.compare_digest(signature, _sign(payload)):
        return None
    try:
        data = json.loads(payload)
        token = PlaybackToken(
            file_uuid=str(data["f"]),
            user_id=int(data["u"]),
            owner_id=int(data["w"]),
            org_id=None if data["o"] is None else int(data["o"]),
            session_id=str(data["s"]),
            route=str(data["m"]),
            audio_stream_index=None if data["a"] is None else int(data["a"]),
            max_height=int(data["h"]),
            expires_at=int(data["e"]),
            segment_count=int(data["n"]),
            video_encoder=str(data.get("d") or "cpu"),
            source=str(data.get("r") or SOURCE_ENGINE),
        )
    except (ValueError, KeyError, TypeError):
        return None
    if token.source not in _SOURCES:
        return None
    if token.expires_at <= (time.time() if now is None else now):
        return None
    return token

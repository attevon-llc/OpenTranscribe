"""Wire format, generation and hashing of service tokens (issue #1393). Pure: no I/O.

``otst_<public id>_<secret>``: the public id is the ``service_token`` row's UUID as 32 lowercase
hex characters, the secret is ``secrets.token_urlsafe(32)`` (256 bits, 43 base64url characters;
Python docs: 32 bytes is the recommended default). The fixed lengths make the split unambiguous
even though the secret alphabet contains ``_``, and give secret scanners a precise regex. Sent as
``Authorization: Bearer <token>`` (RFC 6750 section 2.1).

Only the SHA-256 digest of the full token string is stored (``bearer_secret``; NIST SP 800-63B
section 5.1.2.2, OWASP Password Storage Cheat Sheet: high-entropy look-up secrets take a fast
approved hash). The resolver looks the row up by its public id and then compares digests in
constant time, so it can tell "known token, wrong secret" (audited) from "unknown token".
"""

from __future__ import annotations

import re
from uuid import UUID

from app.auth.bearer_secret import constant_time_equals
from app.auth.bearer_secret import sha256_hex

TOKEN_PREFIX = "otst_"  # noqa: S105 - the token type's public prefix, not a credential  # nosec B105 - the token type's public prefix, not a credential

_TOKEN_RE = re.compile(r"otst_([0-9a-f]{32})_([A-Za-z0-9_-]{43})")


def looks_like_service_token(raw: str | None) -> bool:
    """Prefix test only: decides which resolver a bearer value belongs to, never validity."""
    return raw is not None and raw.startswith(TOKEN_PREFIX)


def parse(raw: str | None) -> tuple[UUID, str] | None:
    """Split a well-formed token into ``(public id, secret)``; ``None`` for any other shape."""
    if not raw:
        return None
    match = _TOKEN_RE.fullmatch(raw)
    if match is None:
        return None
    return UUID(hex=match.group(1)), match.group(2)


def build(token_uuid: UUID, secret: str) -> str:
    """Assemble the plaintext token. Never stored, never logged."""
    return f"{TOKEN_PREFIX}{token_uuid.hex}_{secret}"


def digest(raw: str) -> str:
    """The stored form of a token: SHA-256 hex of the full string."""
    return sha256_hex(raw)


def digest_matches(raw: str, stored_hex: str) -> bool:
    """Constant-time comparison of a presented token with a stored digest."""
    return constant_time_equals(digest(raw), stored_hex)

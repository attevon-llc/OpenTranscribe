"""Service accounts and their scoped, revocable bearer tokens (issue #1393). No FastAPI here.

Three properties this module exists to guarantee:

* **The secret is never stored.** Only the SHA-256 digest of the full token is persisted; the
  plaintext exists in the return value of ``issue_token`` / ``rotate_token`` and nowhere else
  (never logged, never in an exception message).
* **Verification is total.** ``verify`` checks shape, row, secret (constant time), revocation,
  expiry and the owner's state on every request, against the database, so a revocation takes
  effect on the very next request.
* **Revocation is one-way.** ``revoked_at`` is set once and never cleared.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime

from sqlalchemy.orm import Session

from app.auth import service_token_format
from app.core.auth_types import AUTH_TYPE_SERVICE
from app.models.service_token import ServiceToken
from app.models.user import User
from app.services import service_token_queries

logger = logging.getLogger(__name__)


class VerifyOutcome(enum.Enum):
    """Why a presented token did or did not authenticate."""

    OK = "ok"
    MALFORMED = "malformed"
    UNKNOWN = "unknown"
    DIGEST_MISMATCH = "bad_secret"
    REVOKED = "revoked"
    EXPIRED = "expired"
    OWNER_INACTIVE = "owner_inactive"


@dataclass(frozen=True)
class VerifyResult:
    """``token`` and ``owner`` are set whenever a row matched the public id."""

    outcome: VerifyOutcome
    token: ServiceToken | None = None
    owner: User | None = None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def verify(db: Session, raw: str, *, now: datetime | None = None) -> VerifyResult:
    """Resolve a presented ``otst_`` token to its row and owner, or say why not.

    Order matters: the secret is checked before revocation and expiry, so only the holder of
    the secret learns that a token is revoked or expired; anyone else sees ``DIGEST_MISMATCH``.
    """
    parsed = service_token_format.parse(raw)
    if parsed is None:
        return VerifyResult(VerifyOutcome.MALFORMED)
    token_uuid, _secret = parsed
    found = service_token_queries.get_token_with_owner(db, token_uuid)
    if found is None:
        return VerifyResult(VerifyOutcome.UNKNOWN)
    token, owner = found
    if not service_token_format.digest_matches(raw, token.secret_hash):
        return VerifyResult(VerifyOutcome.DIGEST_MISMATCH, token, owner)
    if token.revoked_at is not None:
        return VerifyResult(VerifyOutcome.REVOKED, token, owner)
    current = now or datetime.now(UTC)
    if _aware(token.expires_at) <= current:
        return VerifyResult(VerifyOutcome.EXPIRED, token, owner)
    if owner.auth_type != AUTH_TYPE_SERVICE or not owner.is_active:
        # The first half cannot happen while the shape CHECK and the create path hold; it is
        # checked anyway so a token can never authenticate a person.
        return VerifyResult(VerifyOutcome.OWNER_INACTIVE, token, owner)
    return VerifyResult(VerifyOutcome.OK, token, owner)

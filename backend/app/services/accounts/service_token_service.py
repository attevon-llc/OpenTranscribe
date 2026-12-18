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
import secrets
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from uuid import UUID

from sqlalchemy.orm import Session

from app.auth import service_token_format
from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.auth_types import EXTERNAL_AUTH_NO_PASSWORD
from app.core.constants.accounts import SERVICE_TOKEN_EXPIRING_SOON_DAYS
from app.core.exceptions import ConflictError
from app.core.exceptions import ResourceNotFoundError
from app.core.role_names import ROLE_USER
from app.core.service_scopes import ServiceTokenStatus
from app.models.service_token import ServiceToken
from app.models.user import User
from app.services.accounts import service_token_queries
from app.utils.uuid7 import uuid7

logger = logging.getLogger(__name__)

#: Bytes of entropy behind a token secret: 32 bytes = 256 bits = 43 base64url characters
#: (Python ``secrets`` docs: 32 bytes is the recommended default).
SECRET_ENTROPY_BYTES = 32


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


# --------------------------------------------------------------------------- lifecycle

_NOT_A_SERVICE_ACCOUNT = "Service account not found"
_UNKNOWN_ON_ACCOUNT = "Service token not found"


def display_status(token: ServiceToken, now: datetime | None = None) -> ServiceTokenStatus:
    """``active`` | ``expiring_soon`` | ``expired`` | ``revoked`` | ``rotated``."""
    current = now or datetime.now(UTC)
    if token.revoked_at is not None:
        return "rotated" if token.replaced_by_id is not None else "revoked"
    expires_at = _aware(token.expires_at)
    if expires_at <= current:
        return "rotated" if token.replaced_by_id is not None else "expired"
    if token.replaced_by_id is not None:
        return "rotated"
    if expires_at - current <= timedelta(days=SERVICE_TOKEN_EXPIRING_SOON_DAYS):
        return "expiring_soon"
    return "active"


def require_service_account(db: Session, account_uuid: UUID) -> User:
    """The service account, or 404 (a person's UUID is a 404: tokens are never issued to one)."""
    account = service_token_queries.get_service_account(db, account_uuid)
    if account is None:
        raise ResourceNotFoundError(_NOT_A_SERVICE_ACCOUNT)
    return account


def create_service_account(db: Session, *, name: str, actor: User) -> User:
    """Create and commit a non-person account that can only hold service tokens.

    It has no password, role ``user``, is approved by the acting super_admin, and its address
    is in the reserved ``.invalid`` domain (RFC 6761), so no mail is ever sent to it.
    """
    account_uuid = uuid7()
    account = User(
        uuid=account_uuid,
        email=f"service-{account_uuid.hex}@service-account.invalid",
        full_name=name,
        hashed_password=EXTERNAL_AUTH_NO_PASSWORD,
        auth_type=AUTH_TYPE_SERVICE,
        role=ROLE_USER,
        is_superuser=False,
        is_active=True,
        approval_status="approved",
        approved_by=actor.id,
        approved_at=datetime.now(UTC),
        email_verified=False,
    )
    service_token_queries.add_service_account(db, account)
    db.commit()
    db.refresh(account)
    return account


def _new_token(
    db: Session,
    *,
    account: User,
    name: str,
    scopes: list[str],
    expires_in_days: int,
    rate_limit_per_minute: int,
    max_concurrent_jobs: int,
    actor: User,
) -> tuple[ServiceToken, str]:
    token_uuid = uuid7()
    raw = service_token_format.build(token_uuid, secrets.token_urlsafe(SECRET_ENTROPY_BYTES))
    now = datetime.now(UTC)
    token = ServiceToken(
        uuid=token_uuid,
        owner_user_id=account.id,
        name=name.strip(),
        secret_hash=service_token_format.digest(raw),
        scopes=list(scopes),
        rate_limit_per_minute=rate_limit_per_minute,
        max_concurrent_jobs=max_concurrent_jobs,
        created_by=actor.id,
        created_at=now,
        expires_at=now + timedelta(days=expires_in_days),
    )
    service_token_queries.add_token(db, token)
    return token, raw


def issue_token(
    db: Session,
    *,
    account: User,
    name: str,
    scopes: list[str],
    expires_in_days: int,
    rate_limit_per_minute: int,
    max_concurrent_jobs: int,
    actor: User,
) -> tuple[ServiceToken, str]:
    """Issue and commit a token; return it with its one-time plaintext.

    Raises:
        ConflictError: 409 ``service_account_inactive`` for a deactivated account.
    """
    if not account.is_active:
        raise ConflictError(
            {"code": "service_account_inactive", "message": "The service account is deactivated."}
        )
    token, raw = _new_token(
        db,
        account=account,
        name=name,
        scopes=scopes,
        expires_in_days=expires_in_days,
        rate_limit_per_minute=rate_limit_per_minute,
        max_concurrent_jobs=max_concurrent_jobs,
        actor=actor,
    )
    db.commit()
    db.refresh(token)
    return token, raw


def rotate_token(
    db: Session,
    *,
    account: User,
    token_uuid: UUID,
    grace_period_hours: int,
    expires_in_days: int,
    actor: User,
) -> tuple[ServiceToken, ServiceToken, str]:
    """Replace an active token with a new one carrying the same scopes and limits.

    The old row is locked for the whole unit of work. Grace 0 revokes it at once; a grace over
    0 shortens its expiry to now + grace (never lengthens it). Returns ``(old, new, plaintext)``.

    Raises:
        ResourceNotFoundError: 404, no such token on this account.
        ConflictError: 409 ``service_token_not_active`` for a revoked, expired or rotated token.
    """
    old = service_token_queries.get_token_for_owner(db, account.id, token_uuid, for_update=True)
    if old is None:
        raise ResourceNotFoundError(_UNKNOWN_ON_ACCOUNT)
    if display_status(old) not in ("active", "expiring_soon"):
        raise ConflictError(
            {"code": "service_token_not_active", "message": "Only an active token can rotate."}
        )
    new, raw = _new_token(
        db,
        account=account,
        name=old.name,
        scopes=list(old.scopes),
        expires_in_days=expires_in_days,
        rate_limit_per_minute=old.rate_limit_per_minute,
        max_concurrent_jobs=old.max_concurrent_jobs,
        actor=actor,
    )
    if grace_period_hours == 0:
        service_token_queries.mark_revoked(db, old.id, actor.id)
    else:
        service_token_queries.shorten_expiry(db, old.id, grace_period_hours)
    service_token_queries.set_replaced_by(db, old.id, new.id)
    db.commit()
    db.refresh(old)
    db.refresh(new)
    return old, new, raw


def revoke_token(db: Session, *, account: User, token_uuid: UUID, actor: User) -> ServiceToken:
    """Revoke a token (idempotent: an already-revoked token is returned unchanged).

    Raises:
        ResourceNotFoundError: 404, no such token on this account.
    """
    token = service_token_queries.get_token_for_owner(db, account.id, token_uuid, for_update=True)
    if token is None:
        raise ResourceNotFoundError(_UNKNOWN_ON_ACCOUNT)
    service_token_queries.mark_revoked(db, token.id, actor.id)
    db.commit()
    db.refresh(token)
    return token


@dataclass(frozen=True)
class AccountListing:
    """A page of service accounts with their token roll-up."""

    rows: list[service_token_queries.ServiceAccountRow]
    summaries: dict[int, service_token_queries.TokenSummary]


def list_service_accounts(db: Session, *, before_uuid: UUID | None, limit: int) -> AccountListing:
    """One page of accounts and, in one more statement, their token summaries."""
    rows = service_token_queries.list_service_accounts(db, before_uuid=before_uuid, limit=limit)
    summaries = service_token_queries.token_summaries_for_owners(db, [r.id for r in rows])
    return AccountListing(rows, summaries)


def list_tokens(
    db: Session, account: User, *, before_uuid: UUID | None, limit: int
) -> tuple[list[ServiceToken], dict[int, UUID]]:
    """One page of an account's tokens and the public ids of their successors."""
    tokens = service_token_queries.list_tokens_for_owner(
        db, account.id, before_uuid=before_uuid, limit=limit
    )
    successors = [t.replaced_by_id for t in tokens if t.replaced_by_id is not None]
    return tokens, service_token_queries.uuids_for_token_ids(db, successors)

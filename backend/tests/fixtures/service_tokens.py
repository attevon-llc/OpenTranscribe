"""Build service accounts and tokens directly in the database, for tests (issue #1393).

Rows are inserted in the shape the v473 CHECKs require, without the admin API, so the auth
and route tests do not depend on the routes that issue tokens. Not a fixture plugin: import
the functions and wrap them in a local fixture.
"""

from __future__ import annotations

import secrets
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from sqlalchemy.orm import Session

from app.auth import service_token_format as fmt
from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.auth_types import EXTERNAL_AUTH_NO_PASSWORD
from app.core.service_scopes import SERVICE_TOKEN_SCOPES
from app.models.service_token import ServiceToken
from app.models.user import User
from app.utils.uuid7 import uuid7

ALL_SCOPES: tuple[str, ...] = tuple(SERVICE_TOKEN_SCOPES)


def make_service_account(db: Session, *, name: str | None = None) -> User:
    """A committed service account, named ``e2e-svc-<hex>`` unless told otherwise."""
    hex_id = uuid_pkg.uuid4().hex
    account = User(
        email=f"service-{hex_id}@service-account.invalid",
        full_name=name or f"e2e-svc-{hex_id[:12]}",
        hashed_password=EXTERNAL_AUTH_NO_PASSWORD,
        auth_type=AUTH_TYPE_SERVICE,
        role="user",
        is_superuser=False,
        is_active=True,
        approval_status="approved",
    )
    db.add(account)
    db.commit()
    db.refresh(account)
    return account


def make_token(
    db: Session,
    account: User,
    *,
    scopes: tuple[str, ...] = ALL_SCOPES,
    rate_limit_per_minute: int = 6000,
    max_concurrent_jobs: int = 50,
    expires_in: timedelta = timedelta(days=90),
    created_ago: timedelta = timedelta(0),
) -> tuple[ServiceToken, str]:
    """A committed token row and its plaintext.

    ``created_ago`` back-dates the row, so an already-expired token satisfies the lifetime
    CHECK (``expires_at > created_at``): ``created_ago=2d, expires_in=1d`` expired yesterday.
    """
    token_uuid = uuid7()
    raw = fmt.build(token_uuid, secrets.token_urlsafe(32))
    now = datetime.now(UTC) - created_ago
    row = ServiceToken(
        uuid=token_uuid,
        owner_user_id=account.id,
        name="test token",
        secret_hash=fmt.digest(raw),
        scopes=list(scopes),
        rate_limit_per_minute=rate_limit_per_minute,
        max_concurrent_jobs=max_concurrent_jobs,
        created_at=now,
        expires_at=now + expires_in,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row, raw


def bearer(raw: str) -> dict[str, str]:
    """The Authorization header for a token."""
    return {"Authorization": f"Bearer {raw}"}

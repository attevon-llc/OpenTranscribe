"""Scoped, revocable bearer credential of a service account (``v473``, issue #1393).

A service account is a ``user`` row with ``auth_type = 'service'``; a token belongs to exactly
one. Wire format ``otst_<uuid hex>_<secret>``: the row's ``uuid`` is the public id embedded in
the token, and only the SHA-256 digest of the full token string is stored
(``app/auth/bearer_secret.py``). The plaintext exists once, in the create/rotate response.

The lifetime, scope set and limits are CHECK constraints, not only Python validation, so no
writer can store a token that never expires or carries an unknown scope. The CHECK bodies are
rendered from ``app.core.service_scopes`` and ``app.core.constants`` so the model and the
migration share one source.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.dialects.postgresql import CHAR
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.core.constants.accounts import SERVICE_TOKEN_MAX_CONCURRENT_JOBS
from app.core.constants.accounts import SERVICE_TOKEN_MAX_RATE_PER_MINUTE
from app.core.service_scopes import service_token_scopes_check_sql
from app.db.base import Base
from app.utils.uuid7 import uuid7

#: CHECK bodies shared with ``v473_add_service_tokens`` (its consistency test compares them).
DIGEST_SHAPE_CHECK_SQL = "secret_hash ~ '^[0-9a-f]{64}$'"
RATE_LIMIT_CHECK_SQL = f"rate_limit_per_minute BETWEEN 1 AND {SERVICE_TOKEN_MAX_RATE_PER_MINUTE}"
CONCURRENCY_CHECK_SQL = f"max_concurrent_jobs BETWEEN 1 AND {SERVICE_TOKEN_MAX_CONCURRENT_JOBS}"
# 366, not 365: the API caps at 365 days and a leap day must not trip the database.
LIFETIME_CHECK_SQL = "expires_at > created_at AND expires_at <= created_at + INTERVAL '366 days'"


class ServiceToken(Base):
    """A hashed, scoped, expiring, revocable bearer token of one service account."""

    __tablename__ = "service_token"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, default=uuid7)
    owner_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    secret_hash: Mapped[str] = mapped_column(CHAR(64), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(Text), nullable=False)
    rate_limit_per_minute: Mapped[int] = mapped_column(Integer, nullable=False)
    max_concurrent_jobs: Mapped[int] = mapped_column(Integer, nullable=False)
    created_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Stamped at most once per ``SERVICE_TOKEN_LAST_USED_RESOLUTION_SECONDS``; unindexed on
    #: purpose so the update stays a HOT update.
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: Set once, never cleared.
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    replaced_by_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("service_token.id", ondelete="SET NULL"), nullable=True
    )

    __table_args__ = (
        # Per-request lookup by public id; revoke and rotate by UUID.
        Index("uq_service_token_uuid", "uuid", unique=True),
        # Token list of one account (keyset), the per-account summary, the FK cascade.
        Index("ix_service_token_owner_uuid", "owner_user_id", text("uuid DESC")),
        Index(
            "ix_service_token_created_by",
            "created_by",
            postgresql_where=text("created_by IS NOT NULL"),
        ),
        Index(
            "ix_service_token_revoked_by",
            "revoked_by",
            postgresql_where=text("revoked_by IS NOT NULL"),
        ),
        Index(
            "ix_service_token_replaced_by",
            "replaced_by_id",
            postgresql_where=text("replaced_by_id IS NOT NULL"),
        ),
        CheckConstraint(DIGEST_SHAPE_CHECK_SQL, name="ck_service_token_secret_hash"),
        CheckConstraint(service_token_scopes_check_sql(), name="ck_service_token_scopes"),
        CheckConstraint(RATE_LIMIT_CHECK_SQL, name="ck_service_token_rate_limit"),
        CheckConstraint(CONCURRENCY_CHECK_SQL, name="ck_service_token_concurrency"),
        CheckConstraint(LIFETIME_CHECK_SQL, name="ck_service_token_lifetime"),
    )

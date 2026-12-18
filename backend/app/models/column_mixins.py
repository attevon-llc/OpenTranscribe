"""Column groups that several tables repeat, declared once.

Declarative copies a mixin's column to every class that uses it (SQLAlchemy 2.0, "Composing
Mapped Hierarchies with Mixins"), so these tables cannot drift apart. Each mixin adds exactly
the columns it names, with the type, nullability, index and default the tables already had.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

from sqlalchemy import Boolean
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.utils.uuid7 import uuid7


class IntIdMixin:
    """Adds the integer surrogate key ``id`` (the key every join uses)."""

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)


class UuidMixin:
    """Adds the public identifier ``uuid`` (UUIDv7, unique, indexed)."""

    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )


class UserOwnedMixin:
    """Adds ``user_id``: the owning user, indexed, rows deleted with the user."""

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )


class OrganizationStampMixin:
    """Adds ``organization_id``: the tenancy stamp (nullable, indexed, never a sharing surface)."""

    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id"), nullable=True, index=True
    )


class SharingMixin:
    """Adds ``is_shared`` and ``shared_at`` for rows an owner can share."""

    is_shared: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    shared_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ServerTimestampsMixin:
    """Adds ``created_at`` and ``updated_at``, both stamped by the database clock."""

    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SingleUseTokenMixin:
    """Adds the columns of a single-use expiring token stored only as its SHA-256 hash."""

    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    ip_address: Mapped[str | None] = mapped_column(String(45), nullable=True)

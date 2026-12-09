"""A JSON export job of a person's data: account, one speaker profile, or an org member (v499).

The row is job state; the archive itself is an object under ``exports/<user_uuid>/`` and is that
person's data (``user_id`` ``ON DELETE CASCADE``). At most one pending or running export per person,
scope, profile and organization (``uq_privacy_export_active``, the ``ON CONFLICT`` target).
SQL lives in ``services/privacy/export_queries.py``.
"""

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import CHAR
from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.db.base import Base
from app.utils.uuid7 import uuid7

#: Closed value sets (v499 holds a frozen copy; its test pins them equal).
EXPORT_SCOPES: tuple[str, ...] = ("account", "profile", "org_member")
EXPORT_STATUSES: tuple[str, ...] = ("pending", "running", "ready", "failed", "expired")
ACTIVE_EXPORT_STATUSES: tuple[str, ...] = ("pending", "running")
#: The partial unique index's predicate, also the ``ON CONFLICT`` ``index_where``.
ACTIVE_PREDICATE = "status IN ('pending', 'running')"


class PrivacyExport(Base):
    """One export job and, once ``ready``, where its archive is and until when."""

    __tablename__ = "privacy_export"
    __table_args__ = (
        CheckConstraint(
            "scope IN ('account', 'profile', 'org_member')", name="ck_privacy_export_scope"
        ),
        CheckConstraint(
            "status IN ('pending', 'running', 'ready', 'failed', 'expired')",
            name="ck_privacy_export_status",
        ),
        CheckConstraint(
            "scope = 'profile' OR speaker_profile_id IS NULL", name="ck_privacy_export_profile"
        ),
        CheckConstraint("jsonb_typeof(counts) = 'object'", name="ck_privacy_export_counts"),
        CheckConstraint(
            "status <> 'ready'"
            " OR (object_key IS NOT NULL AND expires_at IS NOT NULL AND sha256 IS NOT NULL)",
            name="ck_privacy_export_ready",
        ),
        CheckConstraint(
            "sha256 IS NULL OR sha256 ~ '^[0-9a-f]{64}$'", name="ck_privacy_export_sha"
        ),
        Index("ix_privacy_export_user_id", "user_id", text("id DESC")),
        Index("ix_privacy_export_due", "expires_at", postgresql_where=text("status = 'ready'")),
        Index("ix_privacy_export_stale", "created_at", postgresql_where=text(ACTIVE_PREDICATE)),
        Index(
            "uq_privacy_export_active",
            "user_id",
            "scope",
            text("COALESCE(speaker_profile_id, 0)"),
            text("COALESCE(organization_id, 0)"),
            unique=True,
            postgresql_where=text(ACTIVE_PREDICATE),
        ),
        Index(
            "ix_privacy_export_profile",
            "speaker_profile_id",
            postgresql_where=text("speaker_profile_id IS NOT NULL"),
        ),
        Index(
            "ix_privacy_export_org",
            "organization_id",
            postgresql_where=text("organization_id IS NOT NULL"),
        ),
        Index(
            "ix_privacy_export_requested_by",
            "requested_by_user_id",
            postgresql_where=text("requested_by_user_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    #: Whose data the archive holds.
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    #: The organization an ``org_member`` export is limited to.
    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id", ondelete="SET NULL"), nullable=True
    )
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    speaker_profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("speaker_profile.id", ondelete="SET NULL"), nullable=True
    )
    requested_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    counts: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

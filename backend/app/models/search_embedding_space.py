"""Vector spaces and which tenant uses which (``v476``, issue #978 phase 2, lane SM-A).

``search_embedding_space`` is one row per vector space (one model fingerprint, one index family
in OpenSearch). ``search_tenant_space`` says which space a tenant reads and writes: one row per
organization plus exactly one row for the personal scope (``organization_id`` NULL). An
organization without a row uses the personal row's space. ``generation`` is the compare-and-set
token of a flip (``services/search/space_queries.py``). The CHECK bodies are shared with the
migration, whose consistency test compares them.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Identity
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

SPACE_STATES = ("building", "live", "retiring", "retired")
SPACE_STATE_CHECK_SQL = "state IN ('building', 'live', 'retiring', 'retired')"
TENANT_PENDING_CHECK_SQL = "pending_space_id IS NULL OR pending_space_id <> space_id"
TENANT_GENERATION_CHECK_SQL = "generation >= 0"


class SearchEmbeddingSpace(Base):
    """One vector space: a model fingerprint and the index family that holds its vectors."""

    __tablename__ = "search_embedding_space"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, default=uuid7)
    space_key: Mapped[str] = mapped_column(String(160), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="building")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("uq_search_embedding_space_uuid", "uuid", unique=True),
        Index("uq_search_embedding_space_key", "space_key", unique=True),
        Index("ix_search_embedding_space_live", "id", postgresql_where=text("state = 'live'")),
        CheckConstraint("jsonb_typeof(spec) = 'object'", name="ck_search_embedding_space_spec"),
        CheckConstraint(SPACE_STATE_CHECK_SQL, name="ck_search_embedding_space_state"),
    )


class SearchTenantSpace(Base):
    """The space one tenant uses; ``organization_id`` NULL is the personal scope (one row)."""

    __tablename__ = "search_tenant_space"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, default=uuid7)
    organization_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("organization.id", ondelete="CASCADE", name="fk_search_tenant_space_org"),
        nullable=True,
    )
    space_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("search_embedding_space.id", name="fk_search_tenant_space_space"),
        nullable=False,
    )
    pending_space_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey("search_embedding_space.id", name="fk_search_tenant_space_pending"),
        nullable=True,
    )
    generation: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    updated_by_user_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("user.id", ondelete="SET NULL", name="fk_search_tenant_space_updated_by"),
        nullable=True,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("uq_search_tenant_space_uuid", "uuid", unique=True),
        Index(
            "uq_search_tenant_space_org",
            "organization_id",
            unique=True,
            postgresql_where=text("organization_id IS NOT NULL"),
        ),
        Index(
            "uq_search_tenant_space_personal",
            text("(organization_id IS NULL)"),
            unique=True,
            postgresql_where=text("organization_id IS NULL"),
        ),
        Index("ix_search_tenant_space_space", "space_id"),
        Index(
            "ix_search_tenant_space_pending",
            "pending_space_id",
            postgresql_where=text("pending_space_id IS NOT NULL"),
        ),
        Index(
            "ix_search_tenant_space_updated_by",
            "updated_by_user_id",
            postgresql_where=text("updated_by_user_id IS NOT NULL"),
        ),
        CheckConstraint(TENANT_PENDING_CHECK_SQL, name="ck_search_tenant_space_pending"),
        CheckConstraint(TENANT_GENERATION_CHECK_SQL, name="ck_search_tenant_space_generation"),
    )

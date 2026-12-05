"""Durable record of a search-index rebuild (``v475``, issue #1232 Lane A, owner decision D7).

One row per rebuild of the chunk plane: what is built from what, in which vector space, and
where the run is. Redis holds only the live lease and the dirty set; a Redis restart loses
neither the history nor a resumable run. Phase 2 extends ``kind`` (``copy``, ``tenant_move``).
The CHECK bodies are shared with the migration (its consistency test compares them).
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
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.db.base import Base

RUN_KINDS = ("rebuild", "copy", "tenant_move")
RUN_STATES = ("building", "swapping", "swapped", "failed", "cancelled", "rolled_back", "retired")
#: States that hold the one-at-a-time slot (the partial unique index).
ACTIVE_RUN_STATES = ("building", "swapping", "swapped")
ACTIVE_STATES_SQL = "state IN ('building', 'swapping', 'swapped')"

TENANT_MOVE_CHECK_SQL = "kind <> 'tenant_move' OR target_space_id IS NOT NULL"
KIND_CHECK_SQL = "kind IN ('rebuild', 'copy', 'tenant_move')"
STATE_CHECK_SQL = (
    "state IN ('building', 'swapping', 'swapped', 'failed', 'cancelled', 'rolled_back', 'retired')"
)


class SearchIndexRun(Base):
    """One rebuild (or, from phase 2, copy or tenant move) of a search index family."""

    __tablename__ = "search_index_run"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, server_default="rebuild")
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    source_index: Mapped[str] = mapped_column(String(255), nullable=False)
    target_index: Mapped[str] = mapped_column(String(255), nullable=False)
    model_name: Mapped[str] = mapped_column(String(255), nullable=False)
    previous_model_name: Mapped[str] = mapped_column(String(255), nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    ml_model_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    previous_ml_model_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    build_pipeline: Mapped[str | None] = mapped_column(String(255), nullable=True)
    triggered_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    total_batches: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # v476 (#978): a tenant move names its tenant (NULL = the personal scope) and both spaces.
    organization_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("organization.id", ondelete="SET NULL", name="fk_search_index_run_organization"),
        nullable=True,
    )
    source_space_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "search_embedding_space.id",
            ondelete="SET NULL",
            name="fk_search_index_run_source_space",
        ),
        nullable=True,
    )
    target_space_id: Mapped[int | None] = mapped_column(
        BigInteger,
        ForeignKey(
            "search_embedding_space.id",
            ondelete="SET NULL",
            name="fk_search_index_run_target_space",
        ),
        nullable=True,
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    swapped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("uq_search_index_run_uuid", "uuid", unique=True),
        Index(
            "uq_search_index_run_one_active",
            text("(true)"),
            unique=True,
            postgresql_where=text(ACTIVE_STATES_SQL),
        ),
        Index("ix_search_index_run_created", text("created_at DESC"), text("id DESC")),
        Index(
            "ix_search_index_run_triggered_by",
            "triggered_by",
            postgresql_where=text("triggered_by IS NOT NULL"),
        ),
        CheckConstraint(TENANT_MOVE_CHECK_SQL, name="ck_search_index_run_tenant_move"),
        CheckConstraint(KIND_CHECK_SQL, name="ck_search_index_run_kind"),
        CheckConstraint("jsonb_typeof(spec) = 'object'", name="ck_search_index_run_spec"),
        CheckConstraint("total_batches >= 0", name="ck_search_index_run_batches"),
        CheckConstraint(STATE_CHECK_SQL, name="ck_search_index_run_state"),
    )

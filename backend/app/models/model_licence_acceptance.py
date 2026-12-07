"""One accepted model licence (v481, D15): who accepted which licence version, when, and how.

Rows are imported from ``<models>/engine/licences/acceptances.jsonl`` (the engine's own record,
written by the setup and download scripts and by the admin UI); every SQL statement over the
table lives in ``app/services/local_models/licence_acceptance_queries``. The CHECK literals
equal revision v481's text (``tests/unit/test_model_licence_acceptance_migration.py``).
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.db.base import Base
from app.utils.uuid7 import uuid7

# ``app.models`` may not import ``app.services``, so the literal is written here and the
# service's ``METHODS`` is pinned to it by the same test.
METHODS = ("setup_script", "download_script", "flag", "first_run_ui", "admin_ui")
ACCEPTED_BY_KINDS = ("os_user", "app_user")


class ModelLicenceAcceptance(Base):
    """An acceptance of the licence ``licence_sha256`` of the model set ``model_id``."""

    __tablename__ = "model_licence_acceptance"
    __table_args__ = (
        CheckConstraint(
            "licence_sha256 ~ '^[0-9a-f]{64}$' AND line_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_model_licence_acceptance_sha",
        ),
        CheckConstraint(
            "method IN (" + ", ".join(f"'{m}'" for m in METHODS) + ")",
            name="ck_model_licence_acceptance_method",
        ),
        CheckConstraint(
            "accepted_by_kind IN ('os_user', 'app_user') "
            "AND (accepted_by_kind = 'app_user') = (accepted_by_user_uuid IS NOT NULL)",
            name="ck_model_licence_acceptance_by",
        ),
        Index("ix_model_licence_acceptance_model_version", "model_id", "licence_sha256"),
        Index(
            "ix_model_licence_acceptance_recent",
            text("accepted_at DESC"),
            text("id DESC"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    model_id: Mapped[str] = mapped_column(Text, nullable=False)
    licence_id: Mapped[str] = mapped_column(Text, nullable=False)
    licence_sha256: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    accepted_by_kind: Mapped[str] = mapped_column(Text, nullable=False)
    accepted_by_user_uuid: Mapped[uuid_pkg.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    accepted_by_os_user: Mapped[str | None] = mapped_column(Text, nullable=True)
    accepted_by_host: Mapped[str | None] = mapped_column(Text, nullable=True)
    method: Mapped[str] = mapped_column(Text, nullable=False)
    tool_version: Mapped[str] = mapped_column(Text, nullable=False)
    line_sha256: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )

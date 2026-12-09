"""One data subject request and how it was answered (v499, issue #1132).

A workflow row: ``received -> in_progress -> completed | rejected``, or ``cancelled`` by the
subject. The log outlives the subject's account: ``subject_user_id`` goes to NULL and the trigger
``trg_data_subject_request_pseudonymise`` blanks ``message`` and ``subject_reference``.
SQL lives in ``services/privacy/dsr_queries.py``.
"""

import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.db.base import Base
from app.utils.uuid7 import uuid7

#: Closed value sets (v499 holds a frozen copy; its test pins them equal).
DSR_KINDS: tuple[str, ...] = (
    "access",
    "export",
    "erasure",
    "rectification",
    "restriction",
    "objection",
)
DSR_STATUSES: tuple[str, ...] = ("received", "in_progress", "completed", "rejected", "cancelled")
DSR_OPEN_STATUSES: tuple[str, ...] = ("received", "in_progress")
DSR_CLOSED_STATUSES: tuple[str, ...] = ("completed", "rejected", "cancelled")
DSR_CHANNELS: tuple[str, ...] = ("self_service", "admin_recorded")
DSR_OUTCOMES: tuple[str, ...] = (
    "fulfilled",
    "partially_fulfilled",
    "refused_identity",
    "refused_exemption",
    "withdrawn_by_subject",
    "no_data",
)
DSR_MESSAGE_MAX = 2000
DSR_SUBJECT_REFERENCE_MAX = 200
DSR_EXTENSION_REASON_MAX = 500
DSR_RESPONSE_NOTE_MAX = 2000


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class DataSubjectRequest(Base):
    """A request by (or about) a person, its deadline, its handling and its outcome."""

    __tablename__ = "data_subject_request"
    __table_args__ = (
        CheckConstraint(_in("kind", DSR_KINDS), name="ck_dsr_kind"),
        CheckConstraint(_in("status", DSR_STATUSES), name="ck_dsr_status"),
        CheckConstraint(_in("channel", DSR_CHANNELS), name="ck_dsr_channel"),
        CheckConstraint(
            "subject_user_uuid IS NOT NULL OR subject_reference IS NOT NULL"
            " OR speaker_profile_id IS NOT NULL OR " + _in("status", DSR_CLOSED_STATUSES),
            name="ck_dsr_subject",
        ),
        CheckConstraint(
            "subject_user_id IS NULL OR subject_user_uuid IS NOT NULL",
            name="ck_dsr_subject_user_uuid",
        ),
        CheckConstraint(
            f"message IS NULL OR char_length(message) <= {DSR_MESSAGE_MAX}",
            name="ck_dsr_message_len",
        ),
        CheckConstraint(
            f"({_in('status', DSR_CLOSED_STATUSES)}) = (completed_at IS NOT NULL)",
            name="ck_dsr_closed",
        ),
        CheckConstraint(
            "outcome IS NULL OR " + _in("outcome", DSR_OUTCOMES), name="ck_dsr_outcome"
        ),
        CheckConstraint(
            "(extended_due_at IS NULL) = (extension_reason IS NULL)", name="ck_dsr_extension"
        ),
        Index("ix_dsr_org_status_id", "organization_id", "status", text("id DESC")),
        Index("ix_dsr_status_id", "status", text("id DESC")),
        Index(
            "ix_dsr_subject_id",
            "subject_user_id",
            text("id DESC"),
            postgresql_where=text("subject_user_id IS NOT NULL"),
        ),
        Index(
            "ix_dsr_open_due",
            "due_at",
            postgresql_where=text(_in("status", DSR_OPEN_STATUSES)),
        ),
        Index(
            "ix_dsr_retain_until",
            "retain_until",
            postgresql_where=text("retain_until IS NOT NULL"),
        ),
        *(
            Index(name, column, postgresql_where=text(f"{column} IS NOT NULL"))
            for name, column in (
                ("ix_dsr_profile", "speaker_profile_id"),
                ("ix_dsr_requested_by", "requested_by_user_id"),
                ("ix_dsr_handled_by", "handled_by_user_id"),
                ("ix_dsr_privacy_export", "privacy_export_id"),
                ("ix_dsr_erasure_ledger", "erasure_ledger_id"),
                ("ix_dsr_consent_record", "consent_record_id"),
            )
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id", ondelete="SET NULL"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="received", server_default="received"
    )
    channel: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    subject_user_uuid: Mapped[uuid_pkg.UUID | None] = mapped_column(
        UUID(as_uuid=True), nullable=True
    )
    #: A subject with no account here, as the operator wrote it.
    subject_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
    speaker_profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("speaker_profile.id", ondelete="SET NULL"), nullable=True
    )
    requested_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    handled_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    extended_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extension_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    response_note: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    privacy_export_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("privacy_export.id", ondelete="SET NULL"), nullable=True
    )
    erasure_ledger_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("erasure_ledger.id", ondelete="SET NULL"), nullable=True
    )
    consent_record_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("voiceprint_consent_record.id", ondelete="SET NULL"), nullable=True
    )
    retain_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

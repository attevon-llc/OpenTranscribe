"""One grant, decline or withdrawal of voiceprint consent for a file or a profile (v498, #1132).

The record is evidence; the state the privacy gate reads lives on the subject's row
(``media_file.voiceprint_consent``, ``speaker_profile.consent_state``). Every change of either
writes one row here in the same transaction. The database trigger
``trg_voiceprint_consent_record_guard`` makes the table append-only, pseudonymises a row when its
file or profile is deleted, and lets only the retention sweep delete it, after ``retain_until``.
SQL lives in ``services/privacy/consent_record_queries.py``.
"""

import uuid as uuid_pkg
from datetime import datetime

from sqlalchemy import CHAR
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.db.base import Base
from app.utils.uuid7 import uuid7

#: The closed value sets of the CHECKs (v498 holds a frozen copy; its test pins them equal).
SUBJECT_KINDS: tuple[str, ...] = ("file", "profile")
ACTIONS: tuple[str, ...] = ("grant", "decline", "withdraw")
PURPOSES: tuple[str, ...] = (
    "voiceprint_create",
    "cross_recording_identification",
    "profile_sharing",
)
LAWFUL_BASES: tuple[str, ...] = (
    "consent",
    "explicit_consent",
    "contract",
    "legal_obligation",
    "legitimate_interests",
    "employment",
    "other",
)
METHODS: tuple[str, ...] = (
    "uploader_statement",
    "subject_self",
    "written_release_on_file",
    "admin_recorded",
    "retention",
    "erasure",
)
#: ``speaker_profile.consent_state`` values (the CHECK lives on that table).
PROFILE_CONSENT_STATES: tuple[str, ...] = ("unspecified", "granted", "withdrawn")
#: Session switch the retention sweep sets LOCAL before deleting expired rows.
RETENTION_SWEEP_SWITCH = "opentranscribe.consent_retention_sweep"
EVIDENCE_REFERENCE_MAX = 200


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class VoiceprintConsentRecord(Base):
    """Who recorded which consent, for what, on which basis and against which notice text."""

    __tablename__ = "voiceprint_consent_record"
    __table_args__ = (
        CheckConstraint(_in("subject_kind", SUBJECT_KINDS), name="ck_vcr_subject_kind"),
        CheckConstraint(_in("action", ACTIONS), name="ck_vcr_action"),
        CheckConstraint(_in("purpose", PURPOSES), name="ck_vcr_purpose"),
        CheckConstraint(_in("lawful_basis", LAWFUL_BASES), name="ck_vcr_lawful_basis"),
        CheckConstraint(_in("method", METHODS), name="ck_vcr_method"),
        CheckConstraint(
            "(notice_key IS NULL) = (notice_version IS NULL)"
            " AND (notice_key IS NULL) = (notice_sha256 IS NULL)"
            " AND (action = 'withdraw' OR notice_key IS NOT NULL)",
            name="ck_vcr_notice",
        ),
        CheckConstraint(
            "notice_sha256 IS NULL OR notice_sha256 ~ '^[0-9a-f]{64}$'", name="ck_vcr_sha"
        ),
        CheckConstraint(
            f"evidence_reference IS NULL OR char_length(evidence_reference) <= "
            f"{EVIDENCE_REFERENCE_MAX}",
            name="ck_vcr_evidence_len",
        ),
        Index(
            "ix_vcr_profile_recorded",
            "speaker_profile_id",
            text("id DESC"),
            postgresql_where=text("speaker_profile_id IS NOT NULL"),
        ),
        Index(
            "ix_vcr_file_recorded",
            "media_file_id",
            text("id DESC"),
            postgresql_where=text("media_file_id IS NOT NULL"),
        ),
        Index("ix_vcr_org_id", "organization_id", text("id DESC")),
        Index(
            "ix_vcr_retain_until",
            "retain_until",
            postgresql_where=text("retain_until IS NOT NULL"),
        ),
        Index(
            "ix_vcr_recorded_by",
            "recorded_by_user_id",
            postgresql_where=text("recorded_by_user_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id", ondelete="SET NULL"), nullable=True
    )
    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    media_file_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_file.id", ondelete="SET NULL"), nullable=True
    )
    speaker_profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("speaker_profile.id", ondelete="SET NULL"), nullable=True
    )
    #: The file's or profile's uuid, kept after the subject is deleted.
    subject_uuid: Mapped[uuid_pkg.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False)
    lawful_basis: Mapped[str] = mapped_column(String(32), nullable=False)
    method: Mapped[str] = mapped_column(String(32), nullable=False)
    notice_key: Mapped[str | None] = mapped_column(String(128), nullable=True)
    notice_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    notice_sha256: Mapped[str | None] = mapped_column(CHAR(64), nullable=True)
    locale: Mapped[str | None] = mapped_column(String(35), nullable=True)
    #: Operator text such as "signed release R-123"; blanked when the subject is deleted.
    evidence_reference: Mapped[str | None] = mapped_column(String(200), nullable=True)
    recorded_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    subject_erased_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    retain_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

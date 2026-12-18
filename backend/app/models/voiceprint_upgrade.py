"""The voiceprint upgrade's durable state (v479, v0.8.0 Wave E).

``VoiceprintUpgradeRun`` is the state machine of the one upgrade (at most one open run),
``VoiceprintUpgradeItem`` one in-scope speaker of it, and ``SpeakerIdentityReview`` a question a
person must answer (an identity the upgrade could not settle by itself). Every SQL statement
over them lives in ``app/services/voiceprint_upgrade/repository``. The CHECK literals come from
``app/services/voiceprint_upgrade/vocab`` and must equal the revision's text (a test compares).
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import SmallInteger
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column

from app.db.base import Base
from app.utils.uuid7 import uuid7


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


# The closed vocabularies. ``app.models`` may not import ``app.services`` (import-linter), so the
# literals are written here and ``tests/unit/voiceprint_upgrade/test_voiceprint_upgrade_vocab_matches_checks.py``
# pins them to ``services/voiceprint_upgrade/vocab.py`` and to revision v479's CHECK text.
RUN_STATES = ("running", "paused", "stopped", "verifying", "complete", "failed")
OPEN_STATES = ("running", "paused", "stopped", "verifying")
PHASES = (
    "prepare",
    "embed_1",
    "rebuild_profiles_1",
    "embed_2",
    "rebuild_profiles_2",
    "embed_3",
    "rebuild_clusters",
    "rematch",
    "catchup",
    "verify",
    "finish",
)
LEGACY_KINDS = ("v3", "v4")
ITEM_STATUSES = ("pending", "done", "skipped_media_missing", "skipped_privacy", "failed", "review")
REVIEW_REASONS = ("rematch_disagrees", "low_confidence", "outlier", "low_quality", "media_missing")
REVIEW_RESOLUTIONS = ("kept", "accepted", "unlinked", "gone")
THROTTLE_MIN, THROTTLE_MAX, THROTTLE_DEFAULT = 5, 100, 25

_OPEN = _in("state", OPEN_STATES)


class VoiceprintUpgradeRun(Base):
    """One run of the upgrade: state machine, phase, keyset cursor, throttle and totals."""

    __tablename__ = "voiceprint_upgrade_run"
    __table_args__ = (
        CheckConstraint(_in("state", RUN_STATES), name="ck_voiceprint_upgrade_run_state"),
        CheckConstraint(_in("phase", PHASES), name="ck_voiceprint_upgrade_run_phase"),
        CheckConstraint(
            f"throttle_pct BETWEEN {THROTTLE_MIN} AND {THROTTLE_MAX}",
            name="ck_voiceprint_upgrade_run_throttle",
        ),
        CheckConstraint(
            _in("legacy_kind", LEGACY_KINDS), name="ck_voiceprint_upgrade_run_legacy_kind"
        ),
        CheckConstraint(
            "jsonb_typeof(cursor) = 'object' AND jsonb_typeof(totals) = 'object' "
            "AND (engine_fingerprint IS NULL OR jsonb_typeof(engine_fingerprint) = 'object')",
            name="ck_voiceprint_upgrade_run_json",
        ),
        # At most one open run: startup detection is idempotent across replicas.
        Index(
            "uq_voiceprint_upgrade_run_open",
            text("(TRUE)"),
            unique=True,
            postgresql_where=text(_OPEN),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    state: Mapped[str] = mapped_column(
        Text, nullable=False, default="running", server_default="running"
    )
    #: Why the run is paused when a person must act (``PauseReason``); NULL after an admin pause.
    pause_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    phase: Mapped[str] = mapped_column(
        Text, nullable=False, default="prepare", server_default="prepare"
    )
    #: ``{phase, file_order, speaker_id}`` of the last claimed file; never an OFFSET.
    cursor: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    throttle_pct: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=THROTTLE_DEFAULT, server_default=str(THROTTLE_DEFAULT)
    )
    legacy_kind: Mapped[str] = mapped_column(Text, nullable=False)
    #: The concrete legacy index the run reads (the alias has already moved to ``speakers_v5``).
    source_index: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    #: ``{total, done, skipped_media_missing, skipped_privacy, failed, review, residuals,
    #: by_phase{1,2,3}}``; see ``vocab.zero_totals``.
    totals: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    engine_fingerprint: Mapped[dict[str, Any] | None] = mapped_column(
        JSONB(none_as_null=True), nullable=True
    )
    #: NULL = started automatically at boot (or the starting account was erased).
    started_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )


class VoiceprintUpgradeItem(Base):
    """One in-scope speaker of a run, with its file's phase and its progress."""

    __tablename__ = "voiceprint_upgrade_item"
    __table_args__ = (
        CheckConstraint("phase BETWEEN 1 AND 3", name="ck_voiceprint_upgrade_item_phase"),
        CheckConstraint(_in("status", ITEM_STATUSES), name="ck_voiceprint_upgrade_item_status"),
        CheckConstraint(
            "file_order = -media_file_id", name="ck_voiceprint_upgrade_item_file_order"
        ),
        # One item per speaker per run; the skipped CSV and rematch keyset.
        Index("uq_voiceprint_upgrade_item_run_speaker", "run_id", "speaker_id", unique=True),
        # The next pending file of a phase (claim_next_file).
        Index(
            "ix_voiceprint_upgrade_item_cursor",
            "run_id",
            "status",
            "phase",
            "file_order",
            "speaker_id",
        ),
        # The rate behind the ETA: items finished in the last N minutes.
        Index(
            "ix_voiceprint_upgrade_item_done_recent",
            "run_id",
            "updated_at",
            postgresql_where=text("status = 'done'"),
        ),
        # ON DELETE CASCADE from a speaker or a file; the file index also serves claim_next_file's
        # second statement (the claimed file's pending items).
        Index("ix_voiceprint_upgrade_item_speaker", "speaker_id"),
        Index("ix_voiceprint_upgrade_item_media_file", "media_file_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    run_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("voiceprint_upgrade_run.id", ondelete="CASCADE"), nullable=False
    )
    speaker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("speaker.id", ondelete="CASCADE"), nullable=False
    )
    media_file_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("media_file.id", ondelete="CASCADE"), nullable=False
    )
    #: Of the FILE (the lowest of its speakers' ranks), so one decode serves all of them.
    phase: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    #: Minus ``media_file_id``: ascending is newest file first.
    file_order: Mapped[int] = mapped_column(BigInteger, nullable=False)
    status: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        default="pending",
        server_default="pending",
    )
    #: An ``ItemReason`` (closed in ``vocab``, not a CHECK).
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(
        SmallInteger, nullable=False, default=0, server_default="0"
    )
    #: The engine's intra-window cosine of the windows used: RAW cosine.
    quality: Mapped[float | None] = mapped_column(
        Float, nullable=True, comment="RAW cosine, never the OpenSearch score"
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class SpeakerIdentityReview(Base):
    """An identity question for a person; the upgrade never settles it by relabelling."""

    __tablename__ = "speaker_identity_review"
    __table_args__ = (
        CheckConstraint(_in("reason", REVIEW_REASONS), name="ck_speaker_identity_review_reason"),
        CheckConstraint(
            "resolution IS NULL OR " + _in("resolution", REVIEW_RESOLUTIONS),
            name="ck_speaker_identity_review_resolution",
        ),
        # list_reviews, owner scope: open reviews newest first, keyset on (created_at, id).
        Index(
            "ix_speaker_identity_review_owner_open",
            "owner_user_id",
            text("created_at DESC"),
            text("id DESC"),
            postgresql_where=text("resolved_at IS NULL"),
        ),
        # list_reviews, org-admin scope.
        Index(
            "ix_speaker_identity_review_org_open",
            "organization_id",
            text("created_at DESC"),
            text("id DESC"),
            postgresql_where=text("resolved_at IS NULL AND organization_id IS NOT NULL"),
        ),
        # A resumed run cannot open the same question twice.
        Index(
            "uq_speaker_identity_review_open",
            "speaker_id",
            "reason",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
        # The review CSV of one run.
        Index("ix_speaker_identity_review_run", "run_id", "id"),
        # ON DELETE CASCADE / SET NULL from the rows a review points at.
        Index("ix_speaker_identity_review_speaker", "speaker_id"),
        Index("ix_speaker_identity_review_media_file", "media_file_id"),
        Index("ix_speaker_identity_review_owner", "owner_user_id"),
        Index(
            "ix_speaker_identity_review_organization",
            "organization_id",
            postgresql_where=text("organization_id IS NOT NULL"),
        ),
        Index(
            "ix_speaker_identity_review_current_profile",
            "current_profile_id",
            postgresql_where=text("current_profile_id IS NOT NULL"),
        ),
        Index(
            "ix_speaker_identity_review_candidate_profile",
            "candidate_profile_id",
            postgresql_where=text("candidate_profile_id IS NOT NULL"),
        ),
        Index(
            "ix_speaker_identity_review_resolved_by",
            "resolved_by_user_id",
            postgresql_where=text("resolved_by_user_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    run_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("voiceprint_upgrade_run.id", ondelete="SET NULL"), nullable=True
    )
    speaker_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("speaker.id", ondelete="CASCADE"), nullable=False
    )
    media_file_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("media_file.id", ondelete="CASCADE"), nullable=False
    )
    owner_user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=True
    )
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    current_profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("speaker_profile.id", ondelete="SET NULL"), nullable=True
    )
    candidate_profile_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("speaker_profile.id", ondelete="SET NULL"), nullable=True
    )
    #: RAW cosine of the speaker's voice to the candidate profile, never the OpenSearch score.
    confidence: Mapped[float | None] = mapped_column(
        Float,
        nullable=True,
        comment="RAW cosine of the speaker voice to the candidate profile, never the "
        "OpenSearch (1 + cosine) / 2 score",
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by_user_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="SET NULL"), nullable=True
    )
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)

"""A live transcription session and its checkpoints (v0.8.0, issue #69).

A session is the record of one microphone stream between a browser and the engine
(``docs/design/v080_opt_wave4_plan.md`` section 3.1). It owns exactly one ``media_file`` row
(``media_file.live`` is true) that becomes an ordinary recording when the session ends. The
engine is the authority on audio and text while the socket is open; this row is the authority on
whether a session is alive: the live token's ``exp`` bounds only the connect.

``state`` follows the lifecycle diagram of the plan. ``live_session_checkpoint`` holds the
engine's 30-second snapshots until the draft is built from them (written by L4-E).
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import UniqueConstraint
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.db.base import Base
from app.utils.uuid7 import uuid7

#: Lifecycle states (plan section 3.1). v480 holds a frozen copy in its CHECK; a test compares.
STATES: tuple[str, ...] = ("minted", "open", "ending", "ended", "abandoned", "recovered")
#: States in which the engine may still be talking to Python about the session. The set the
#: ``LiveControl`` token check accepts (plan section 3.3).
CONTROL_STATES: tuple[str, ...] = ("minted", "open", "ending")
#: The concrete engines a session can run on (``engine: "auto"`` resolves to one of these).
ENGINES: tuple[str, ...] = ("nvidia_streaming", "parakeet", "whisper")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class LiveSession(Base):
    """One live session: who, on which engine, and where it is in its lifecycle."""

    __tablename__ = "live_session"
    __table_args__ = (
        CheckConstraint(_in("state", STATES), name="ck_live_session_state"),
        CheckConstraint(_in("engine_resolved", ENGINES), name="ck_live_session_engine_resolved"),
        CheckConstraint(
            "checkpoint_seq >= 0 AND (archive IS NULL OR jsonb_typeof(archive) = 'object')",
            name="ck_live_session_values",
        ),
        # The sweeper: sessions of one state ordered by their last sign of life, keyset-paged on
        # (last_heartbeat_at, id). A minted row starts with last_heartbeat_at = created_at.
        Index("ix_live_session_state_heartbeat", "state", "last_heartbeat_at", "id"),
        # The per-user cap: this user's sessions that are not finished.
        Index("ix_live_session_user_state", "user_id", "state"),
        # ON DELETE CASCADE from the organization must not scan the table.
        Index(
            "ix_live_session_organization",
            "organization_id",
            postgresql_where=text("organization_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7
    )
    #: One file per session; deleting the file deletes the session.
    media_file_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("media_file.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    organization_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("organization.id", ondelete="CASCADE"), nullable=True
    )
    #: The engine the slot was reserved on (``CapacityReply.engine_id``); the token's ``eng``.
    engine_id: Mapped[str] = mapped_column(String(128), nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="minted", server_default="minted"
    )
    #: A language code, or ``auto``.
    language: Mapped[str] = mapped_column(String(16), nullable=False)
    #: What the user asked for: ``auto`` or an engine of ``ENGINES``.
    engine_requested: Mapped[str] = mapped_column(String(32), nullable=False)
    #: What ``auto`` resolved to: an engine of ``ENGINES``.
    engine_resolved: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_heartbeat_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)
    #: The engine's archive report. Segments layout: ``{"layout": "segments", total_samples,
    #: segments, pcm_sha256, holes, complete}`` from ``SessionEnded``, then the assembly adds
    #: ``object_key``, ``bytes``, ``pcm_sha256``, ``holes_filled``, ``complete`` and
    #: ``dispatched``. A checkpoint may carry a legacy multipart report (``object_key``,
    #: ``upload_id``, ``parts``).
    archive: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    checkpoint_seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )


class LiveSessionCheckpoint(Base):
    """The segments the engine finalised between two checkpoints of one session."""

    __tablename__ = "live_session_checkpoint"
    __table_args__ = (
        # Idempotence of a retried Checkpoint call, and the FK's index.
        UniqueConstraint("live_session_id", "seq", name="uq_live_session_checkpoint_seq"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    live_session_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("live_session.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

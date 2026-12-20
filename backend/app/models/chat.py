"""RAG chat models — conversations and their messages (issue #52).

Conversations are strictly private to their creator: ``organization_id`` is the
tenancy/billing stamp (v372/v373 pattern), never a sharing surface. Messages
inherit authorization from their conversation, so every lookup goes through an
ownership-checked conversation join rather than querying ``chat_message`` directly.
"""

import uuid as uuid_pkg
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger
from sqlalchemy import Boolean
from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import UniqueConstraint
from sqlalchemy import func
from sqlalchemy import text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship

from app.db.base import Base
from app.models.column_mixins import IntIdMixin
from app.models.column_mixins import OrganizationStampMixin
from app.models.column_mixins import UuidMixin
from app.utils.uuid7 import uuid7

# Message roles / lifecycle states, kept as plain strings to match the VARCHAR
# columns (the schema deliberately avoids native enums — see v073).
ROLE_USER = "user"
ROLE_ASSISTANT = "assistant"

STATUS_STREAMING = "streaming"
STATUS_COMPLETE = "complete"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"
STATUS_SUPERSEDED = "superseded"  # replaced by a regenerated answer

# What became of an assistant answer once a recording it drew on was destroyed (issue #1213).
# NULL = nothing happened. The policy that picks one is ``services/chat/derived_message_policy``.
SOURCE_STATE_DELETED = "source_deleted"  # ordinary delete: the text stays, marked
SOURCE_STATE_WITHDRAWN = "withdrawn"  # erasure: the text is emptied
SOURCE_STATES = (SOURCE_STATE_DELETED, SOURCE_STATE_WITHDRAWN)


class ChatProject(IntIdMixin, UuidMixin, OrganizationStampMixin, Base):
    """A workspace grouping conversations about one recurring subject.

    Carries two things a plain folder does not: a pinned transcript ``scope``
    that every conversation inside inherits, and ``system_prompt`` — prompt
    layer 3, between the user's account default and a per-conversation
    override — for standing background about this client or meeting.

    Private to its creator, like :class:`ChatConversation`. ``organization_id``
    is a tenancy stamp, not a sharing surface.
    """

    __tablename__ = "chat_project"

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Prompt layer 3. Appended beneath the base rules and the user's default,
    # above any per-conversation override. Never displaces the base rules.
    system_prompt: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Default retrieval scope, same JSONB shape as ChatConversation.context.
    scope: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # Set when an erasure removed the last recording the scope named (v524). An emptied scope
    # reads as "all accessible", so this flag is what keeps it unavailable until the user
    # chooses a new one; a scope PATCH clears it.
    scope_withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    llm_config_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user_llm_settings.id", ondelete="SET NULL"), nullable=True
    )
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    conversations: Mapped[list["ChatConversation"]] = relationship(
        "ChatConversation",
        back_populates="project",
        # Deliberately NOT delete-orphan: removing a project must leave its
        # conversations ungrouped, never destroy them.
        passive_deletes=True,
    )

    @property
    def default_scope(self) -> dict[str, list]:
        """Pinned scope with every key present (empty lists when unset).

        Mirrors :attr:`ChatConversation.scope` so the resolver reads either
        without a second code path.
        """
        raw = self.scope or {}
        return {
            "file_uuids": list(raw.get("file_uuids") or []),
            "collection_uuids": list(raw.get("collection_uuids") or []),
            "tag_names": list(raw.get("tag_names") or []),
            "speakers": list(raw.get("speakers") or []),
        }

    @property
    def has_scope(self) -> bool:
        """Whether this project pins any recording scope at all."""
        s = self.default_scope
        return bool(s["file_uuids"] or s["collection_uuids"] or s["tag_names"])


class ChatConversation(IntIdMixin, UuidMixin, OrganizationStampMixin, Base):
    """One chat thread: its pinned transcript scope, settings and message list."""

    __tablename__ = "chat_conversation"
    # The sidebar's keyset order; built CONCURRENTLY by ``app/db/list_indexes.py``.
    __table_args__ = (
        Index(
            "ix_chat_conversation_user_recency",
            "user_id",
            func.coalesce(text("last_message_at"), text("created_at")),
            "id",
        ),
    )

    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    # NULL = ungrouped, which is every conversation created before v376.
    project_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("chat_project.id", ondelete="SET NULL"), nullable=True, index=True
    )
    title: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Pinned retrieval scope: {"file_uuids": [], "collection_uuids": [], "tag_names": []}
    # All-empty means "every transcript I can access" (authz still applies at query time).
    context: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    # See ``ChatProject.scope_withdrawn_at`` (v524).
    scope_withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    llm_config_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("user_llm_settings.id", ondelete="SET NULL"), nullable=True
    )
    # Per-conversation overrides:
    # {"use_context": bool, "system_prompt": str|None, "temperature": float|None,
    #  "search_mode": "hybrid"|"semantic"|"keyword"|None}
    settings: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    is_archived: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    last_message_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    messages: Mapped[list["ChatMessage"]] = relationship(
        "ChatMessage",
        back_populates="conversation",
        cascade="all, delete-orphan",
        order_by="ChatMessage.id",
    )

    project: Mapped["ChatProject | None"] = relationship(
        "ChatProject", back_populates="conversations"
    )

    @property
    def scope(self) -> dict[str, list]:
        """Pinned scope with every key present (empty lists when unset).

        Defaulting missing keys matters for forward compatibility: conversations
        created before ``speakers`` existed have no such key in their JSONB, and
        must still deserialize into a valid scope.
        """
        raw = self.context or {}
        return {
            "file_uuids": list(raw.get("file_uuids") or []),
            "collection_uuids": list(raw.get("collection_uuids") or []),
            "tag_names": list(raw.get("tag_names") or []),
            "speakers": list(raw.get("speakers") or []),
        }


class ChatMessage(Base):
    """One turn in a conversation, with its citations and token accounting.

    ⚠️ **The two text fields are stored under DIFFERENT policies, and treating them
    as one is issue #863.**

    * ``content`` / ``reasoning_content`` are masked by ``chat/output_redactor``
      before they are accumulated, so the row always holds the *display*-masked
      text the reader already saw.
    * ``citations[].snippet`` is masked only insofar as the **egress** policy
      masked the chunk it was sliced from — and on a deployment running a local
      model that policy deliberately masks nothing (``redaction/llm_guard``). So a
      snippet here can be raw transcript text. Any surface that hands this column
      to a user must mask it for itself; ``chat/export_redaction.py`` is the one
      that does.
    """

    __tablename__ = "chat_message"
    __table_args__ = (
        CheckConstraint(
            "source_state IS NULL OR source_state IN ('source_deleted', 'withdrawn')",
            name="ck_chat_message_source_state",
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, index=True)
    uuid: Mapped[uuid_pkg.UUID] = mapped_column(
        UUID(as_uuid=True), unique=True, nullable=False, default=uuid7, index=True
    )
    conversation_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("chat_conversation.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    # A provider's separately-streamed reasoning/"thinking" text (v384), persisted so
    # it is still visible when a conversation is reloaded rather than only during the
    # live stream. NULL for user messages and for any assistant reply whose provider
    # never streamed reasoning at all — the UI's collapsible block only renders when
    # this is non-empty.
    reasoning_content: Mapped[str | None] = mapped_column(Text, nullable=True)
    # A list of citation objects: id, file_uuid, title, chunk_index, start_time, end_time,
    # speaker and snippet.
    citations: Mapped[list | None] = mapped_column(JSONB, nullable=True)
    # Diagnostics only — ids, counts and timings; never prompt/answer text.
    msg_metadata: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    prompt_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_estimated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    model: Mapped[str | None] = mapped_column(String(100), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default=STATUS_COMPLETE)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    # One of SOURCE_STATES once a recording this answer drew on was destroyed (v474,
    # ``ck_chat_message_source_state``); NULL otherwise. Never English text: the UI renders it.
    source_state: Mapped[str | None] = mapped_column(String(16), nullable=True)
    source_state_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    conversation: Mapped["ChatConversation"] = relationship(
        "ChatConversation", back_populates="messages"
    )


class ChatMessageSource(Base):
    """One recording an assistant answer drew on: cited, or offered to the model (v474).

    Integer keys only, never on the wire. ``media_file_id`` goes NULL when the file row is
    deleted (``ON DELETE SET NULL``): the surviving row is the signal that a source was
    destroyed, which the daily sweep uses to recover a destroy that bypassed the policy hook.
    Written once per turn by ``chat/message_source_queries.insert_message_sources``.
    """

    __tablename__ = "chat_message_source"
    __table_args__ = (
        # Also serves every lookup by message_id (its leading column): no second index.
        UniqueConstraint("message_id", "media_file_id", name="uq_chat_message_source_message_file"),
        # The destroy path: which messages drew on these files.
        Index(
            "ix_chat_message_source_file",
            "media_file_id",
            postgresql_where=text("media_file_id IS NOT NULL"),
        ),
        # The recovery sweep: messages with a destroyed source.
        Index(
            "ix_chat_message_source_orphan",
            "message_id",
            postgresql_where=text("media_file_id IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    message_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("chat_message.id", ondelete="CASCADE"), nullable=False
    )
    media_file_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_file.id", ondelete="SET NULL"), nullable=True
    )
    cited: Mapped[bool] = mapped_column(Boolean, nullable=False)

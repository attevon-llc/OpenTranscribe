"""Which of a user's LLM connections serves one kind of work (v0.10.0, plan section 7.1).

One row per ``(user, task)``. Deleting the connection deletes the row (``ON DELETE CASCADE``), so
the task falls back to the user's default connection instead of keeping a pointer that no longer
resolves, which is what the ``active_llm_config_id`` setting does today. Whether the user may
still USE the connection (own, or shared in their tenant) is re-checked each time it is resolved.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import CheckConstraint
from sqlalchemy import DateTime
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import UniqueConstraint
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.sql import func

from app.core.enums import LLMTask
from app.db.base import Base

#: v490 holds a frozen copy in its CHECK; a test compares the two.
TASKS: tuple[str, ...] = tuple(t.value for t in LLMTask)


class LLMTaskAssignment(Base):
    """A user's choice of connection for one task."""

    __tablename__ = "llm_task_assignment"
    __table_args__ = (
        # Serves the resolver (`WHERE user_id = ? AND task = ?`) and the per-user listing.
        UniqueConstraint("user_id", "task", name="uq_llm_task_assignment_user_task"),
        # "Which tasks use this connection" and the cascade from `user_llm_settings`.
        Index("ix_llm_task_assignment_config", "llm_config_id"),
        CheckConstraint(
            "task IN (" + ", ".join(f"'{t}'" for t in TASKS) + ")",
            name="ck_llm_task_assignment_task",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False
    )
    task: Mapped[str] = mapped_column(String(32), nullable=False)
    llm_config_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user_llm_settings.id", ondelete="CASCADE"), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

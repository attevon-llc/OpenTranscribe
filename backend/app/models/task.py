"""``Task``: pipeline bookkeeping, one row per Celery task run (keyed by the Celery task id)."""

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import DateTime
from sqlalchemy import Float
from sqlalchemy import ForeignKey
from sqlalchemy import Index
from sqlalchemy import Integer
from sqlalchemy import String
from sqlalchemy import Text
from sqlalchemy import text
from sqlalchemy.orm import Mapped
from sqlalchemy.orm import mapped_column
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base
from app.models.ownership import OwnerSinceMixin

if TYPE_CHECKING:
    from app.models.media import MediaFile
    from app.models.user import User


#: The partial UNIQUE index behind "one active task row per file and step" (``v448``, issue
#: #1185). Named here so code that must tell its violation apart from any other integrity error
#: (``services.jobs.task_row_supersede_queries.is_active_row_conflict``) matches on one definition.
TASK_ACTIVE_INDEX = "uq_task_active_per_file_type"


class Task(OwnerSinceMixin, Base):
    """One run of a pipeline step, keyed by its Celery task id."""

    __tablename__ = "task"

    # A file has at most one pending/in_progress row per task_type (corpus-wide rows with no
    # file are exempt: NULLs are distinct). Mirrors ``v448``; the migration resolves existing
    # duplicates first and the writers (``create_task_record``, the reopen paths) take the
    # conflict deliberately rather than swallowing it.
    __table_args__ = (
        Index(
            TASK_ACTIVE_INDEX,
            "media_file_id",
            "task_type",
            unique=True,
            postgresql_where=text("status IN ('pending', 'in_progress')"),
        ),
    )

    id: Mapped[str] = mapped_column(String, primary_key=True)  # Celery task ID
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("user.id"), nullable=False)
    media_file_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("media_file.id"), nullable=True
    )
    task_type: Mapped[str] = mapped_column(
        String, nullable=False
    )  # E.g., "transcription", "summarization"
    status: Mapped[str] = mapped_column(
        String, nullable=False
    )  # "pending", "in_progress", "completed", "failed"
    progress: Mapped[float | None] = mapped_column(Float, default=0.0)  # Progress as percentage
    created_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), onupdate=func.now()
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Relationships
    user: Mapped["User"] = relationship("User")
    media_file: Mapped["MediaFile | None"] = relationship("MediaFile", back_populates="tasks")

    # ⚠️ Do NOT add a non-mapped attribute here to carry a computed value out of a
    # helper. A `duration_seconds` transient briefly lived on this class for issue
    # #753's notification chip and was wrong twice over: as a bare `float | None` it
    # raised `MappedAnnotationError` at class-definition time (SQLAlchemy 2.0
    # Annotated Declarative scans every annotated class attribute and rejects anything
    # that is neither `Mapped[...]` nor `ClassVar[...]`), so `import app.models.media`
    # (where `Task` lived then) failed and the whole app refused to start; and as a `ClassVar[...]` it satisfied
    # SQLAlchemy but made every write a mypy error, because assigning to a ClassVar
    # through an instance is a type error even though Python permits it.
    #
    # The value is now simply RETURNED — `task_status.update_task_status_with_duration`
    # hands back `(task, duration_seconds)`. Smuggling a computed value out on an ORM
    # object was fighting both tools because it was the wrong shape.

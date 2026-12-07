"""Wire shape of a file's persisted stage records (issue #1171).

Served by ``GET /api/files/{uuid}/stage-timings``. Internal integer keys never appear: a
record is named by its public ``uuid`` and the file by its uuid.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel


class StageRecordOut(BaseModel):
    """One run of one stage. ``rtf`` is audio seconds per wall second, when both are known."""

    uuid: UUID
    task_id: str
    stage: str
    source: str
    started_at: datetime
    duration_ms: int
    outcome: str
    device: str | None
    audio_seconds: float | None
    rtf: float | None


class StageTimingsResponse(BaseModel):
    """A page of a file's stage records in start order; ``next_after`` continues the list."""

    file_id: str
    records: list[StageRecordOut]
    next_after: UUID | None

"""The reads of the rediarize task: the repository layer. Nothing here commits."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.pipeline_timing import FilePipelineTiming


def recorded_asr_provider(db: Session, file_id: int) -> str | None:
    """The ASR provider the pipeline recorded for this file, or ``None`` when it recorded none."""
    provider = db.execute(
        select(FilePipelineTiming.asr_provider)
        .where(FilePipelineTiming.file_id == file_id)
        .order_by(FilePipelineTiming.task_id)
        .limit(1)
    ).scalar()
    return str(provider) if provider else None

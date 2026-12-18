"""The read ``purge`` selects injected files with (repository layer, no commits)."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.scripts.corpus_injection.eval_rows import RAG_EVAL_KEY


def injected_files(db: Session, user_id: int, corpus: str, seed: str) -> list[MediaFile]:
    """The user's files whose ``rag_eval`` block says injected for ``(corpus, seed)``, by id."""
    return list(
        db.execute(
            select(MediaFile)
            .where(MediaFile.user_id == user_id)
            .where(MediaFile.metadata_important[RAG_EVAL_KEY]["injected"].as_boolean().is_(True))
            .where(MediaFile.metadata_important[RAG_EVAL_KEY]["corpus"].as_string() == corpus)
            .where(MediaFile.metadata_important[RAG_EVAL_KEY]["seed"].as_string() == seed)
            .order_by(MediaFile.id)
        )
        .scalars()
        .all()
    )

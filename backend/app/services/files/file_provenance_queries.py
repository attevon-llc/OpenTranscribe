"""Statements behind ``file_provenance``: the one writer of ``media_file.processing_provenance``.

Every function takes the caller's ``Session`` first; none commits.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.media import MediaFile

#: One ``UPDATE ... jsonb_set`` so concurrent stages (summary, topics, speaker names) never
#: overwrite each other: no read-modify-write.
_MERGE_SQL = text(
    """
    UPDATE media_file
       SET processing_provenance = jsonb_set(
             CASE WHEN jsonb_typeof(processing_provenance -> 'steps') = 'object'
                  THEN processing_provenance
                  ELSE '{"v": 1, "steps": {}}'::jsonb END,
             ARRAY['steps', CAST(:stage AS text)],
             CAST(:entry AS jsonb),
             true)
     WHERE id = :file_id
    """
)

#: A new transcription run starts a fresh document: the steps of an earlier run (its
#: speakers, voiceprints, summary) no longer describe this transcript.
_NEW_RUN_SQL = text(
    """
    UPDATE media_file
       SET processing_provenance = jsonb_build_object(
             'v', 1, 'steps', jsonb_build_object(CAST(:stage AS text), CAST(:entry AS jsonb)))
     WHERE id = :file_id
    """
)


def write_stage(db: Session, file_id: int, stage: str, entry_json: str, *, new_run: bool) -> None:
    """Set ``stage``'s entry in the file's provenance, or replace the document when ``new_run``."""
    db.execute(
        _NEW_RUN_SQL if new_run else _MERGE_SQL,
        {"file_id": file_id, "stage": stage, "entry": entry_json},
    )


def set_diarization_columns(
    db: Session, file_id: int, provider: str | None, model: str | None
) -> bool:
    """Record the detector that ran on the file and clear its disabled flag.

    Returns:
        False when the file is gone.
    """
    media_file = db.get(MediaFile, file_id)
    if media_file is None:
        return False
    media_file.diarization_provider = provider
    media_file.diarization_model = model
    media_file.diarization_disabled = False
    return True


def diarization_provider_of(db: Session, file_id: int) -> str | None:
    """The diarization provider recorded on a file, or None."""
    provider: str | None = (
        db.query(MediaFile.diarization_provider).filter(MediaFile.id == file_id).scalar()
    )
    return provider

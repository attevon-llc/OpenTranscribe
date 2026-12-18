"""SQL of a file's stored summary columns."""

from collections.abc import Collection

from sqlalchemy.orm import Session

from app.models.media import MediaFile


def clear_columns(db: Session, file_id: int, columns: Collection[str]) -> None:
    """Set the named ``media_file`` columns of file ``file_id`` to NULL; does not commit.

    The caller validates the names (``file_summary_writes.clear_summary_columns``).
    """
    db.query(MediaFile).filter(MediaFile.id == file_id).update(
        {getattr(MediaFile, name): None for name in columns}, synchronize_session=False
    )

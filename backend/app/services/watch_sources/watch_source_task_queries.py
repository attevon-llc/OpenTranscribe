"""The statements of the watch-source tasks: the repository layer.

Every function takes the task's ``Session`` first and none commits. The per-file tracking reads
take a whole batch of remote paths and answer in one statement, so a scan never runs one lookup
per file.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile


def source_by_id(db: Session, source_id: int) -> WatchSource | None:
    """The watch source with this primary key, or ``None``."""
    return db.execute(select(WatchSource).where(WatchSource.id == source_id)).scalars().first()


def enabled_sources(db: Session) -> list[WatchSource]:
    """Every enabled watch source (the scheduler reads the few sources an install has)."""
    return list(
        db.execute(select(WatchSource).where(WatchSource.is_enabled.is_(True))).scalars().all()
    )


def terminal_paths(db: Session, source_id: int, statuses: Collection[str]) -> set[str]:
    """Remote paths of the source already in one of the terminal ``statuses``."""
    return {
        str(path)
        for path in db.execute(
            select(WatchSourceFile.remote_path).where(
                WatchSourceFile.watch_source_id == source_id,
                WatchSourceFile.status.in_(list(statuses)),
            )
        ).scalars()
    }


def tracked_files_by_path(
    db: Session, source_id: int, paths: Collection[str]
) -> dict[str, WatchSourceFile]:
    """The tracking rows of the source for these remote paths, in one statement."""
    if not paths:
        return {}
    rows = db.execute(
        select(WatchSourceFile).where(
            WatchSourceFile.watch_source_id == source_id,
            WatchSourceFile.remote_path.in_(list(paths)),
        )
    ).scalars()
    return {str(row.remote_path): row for row in rows}

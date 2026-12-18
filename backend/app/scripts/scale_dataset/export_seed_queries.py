"""The keyset-paged reads ``seed-export`` makes: completed files, then their speakers and segments."""

from __future__ import annotations

from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.scripts.scale_dataset.tables import SEED_FILE_COLUMNS

_FILES_SQL = text(
    "SELECT id, uuid, storage_path, " + ", ".join(f'"{c}"' for c in SEED_FILE_COLUMNS) + " "
    "FROM media_file WHERE status = 'completed' AND deleted_at IS NULL AND id > :last "
    "AND (CAST(:owner AS integer) IS NULL OR user_id = :owner) ORDER BY id LIMIT :n"
)


def completed_files_page(
    conn: Connection, last: int, owner_id: int | None, n: int
) -> list[dict[str, Any]]:
    """The next ``n`` completed, undeleted files with id above ``last`` (one owner when given)."""
    rows = conn.execute(_FILES_SQL, {"last": last, "owner": owner_id, "n": n}).mappings().all()
    return [dict(r) for r in rows]


def speaker_rows(conn: Connection, file_ids: list[int]) -> list[Any]:
    """``(id, media_file_id, name, display_name)`` of the files' speakers, by id."""
    return list(
        conn.execute(
            text(
                "SELECT id, media_file_id, name, display_name FROM speaker "
                "WHERE media_file_id = ANY(:ids) ORDER BY id"
            ),
            {"ids": file_ids},
        )
    )


def segment_rows(conn: Connection, file_ids: list[int]) -> list[Any]:
    """The files' segments as ``(media_file_id, speaker_id, start, end, text, confidence, words)``."""
    return list(
        conn.execute(
            text(
                "SELECT media_file_id, speaker_id, start_time, end_time, text, confidence, words "
                "FROM transcript_segment WHERE media_file_id = ANY(:ids) "
                "ORDER BY media_file_id, start_time, id"
            ),
            {"ids": file_ids},
        )
    )

"""SQL for ``chat_message_source`` and the ``source_state`` it drives (issue #1213).

The repository half of ``derived_message_policy``: every statement is set-based (one per call,
never one per message) and names the index it uses. Nothing here commits; each runs in the
caller's transaction, which for the destroy path is the file row delete's own.
"""

from __future__ import annotations

from collections.abc import Iterable
from collections.abc import Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.chat import SOURCE_STATE_DELETED
from app.models.chat import SOURCE_STATE_WITHDRAWN


def insert_message_sources(db: Session, message_id: int, pairs: Sequence[tuple[str, bool]]) -> None:
    """Link one assistant message to the recordings it drew on, in one statement.

    ``pairs`` is ``provenance_pairs``' output: valid UUID strings from the turn's already
    authorized evidence. A file deleted meanwhile has no row and is simply not linked; a
    repeated call is a no-op (``uq_chat_message_source_message_file``).
    """
    if not pairs:
        return
    db.execute(
        text(
            """
            INSERT INTO chat_message_source (message_id, media_file_id, cited)
            SELECT :mid, f.id, f.uuid = ANY(CAST(:cited AS uuid[]))
            FROM media_file f
            WHERE f.uuid = ANY(CAST(:offered AS uuid[]))
            ON CONFLICT (message_id, media_file_id) DO NOTHING
            """
        ),
        {
            "mid": message_id,
            "offered": [u for u, _ in pairs],
            "cited": [u for u, cited in pairs if cited],
        },
    )


def mark_messages_for_files(db: Session, file_ids: Sequence[int]) -> int:
    """Mark every unmarked answer derived from these files ``source_deleted``; text untouched.

    The subquery uses ``ix_chat_message_source_file``; so does the withdraw below.
    """
    result = db.execute(
        text(
            """
            UPDATE chat_message SET source_state = :state, source_state_at = now()
            WHERE source_state IS NULL AND id IN (
                SELECT message_id FROM chat_message_source
                WHERE media_file_id = ANY(CAST(:ids AS integer[]))
            )
            """
        ),
        {"ids": list(file_ids), "state": SOURCE_STATE_DELETED},
    )
    return int(getattr(result, "rowcount", 0) or 0)


def withdraw_messages_for_files(db: Session, file_ids: Sequence[int]) -> int:
    """Empty every answer derived from these files and mark it ``withdrawn``.

    Overrides an earlier ``source_deleted`` mark (a later erasure of another source is still an
    erasure); a message already withdrawn is not rewritten.
    """
    result = db.execute(
        text(
            """
            UPDATE chat_message
            SET source_state = :state, source_state_at = now(),
                content = '', reasoning_content = NULL
            WHERE source_state IS DISTINCT FROM :state AND id IN (
                SELECT message_id FROM chat_message_source
                WHERE media_file_id = ANY(CAST(:ids AS integer[]))
            )
            """
        ),
        {"ids": list(file_ids), "state": SOURCE_STATE_WITHDRAWN},
    )
    return int(getattr(result, "rowcount", 0) or 0)


def mark_orphaned_messages(db: Session) -> int:
    """Mark every unmarked answer with a destroyed source (``ix_chat_message_source_orphan``).

    Recovery for a destroy that removed the file row without the policy hook: the FK left the
    source row with ``media_file_id`` NULL. Idempotent.
    """
    result = db.execute(
        text(
            """
            UPDATE chat_message SET source_state = :state, source_state_at = now()
            WHERE source_state IS NULL
              AND id IN (SELECT message_id FROM chat_message_source WHERE media_file_id IS NULL)
            """
        ),
        {"state": SOURCE_STATE_DELETED},
    )
    return int(getattr(result, "rowcount", 0) or 0)


def quarantined_source_message_ids(db: Session, message_ids: Iterable[int]) -> set[int]:
    """The subset of ``message_ids`` that drew on a recording now under takedown.

    One query for a whole page. Either side may lead: the page's sources by
    ``uq_chat_message_source_message_file`` then the ``media_file`` primary key, or, while few
    files are under takedown, ``ix_media_file_is_quarantined`` then the sources by
    ``ix_chat_message_source_file``.
    """
    ids = list(message_ids)
    if not ids:
        return set()
    rows = db.execute(
        text(
            """
            SELECT DISTINCT s.message_id
            FROM chat_message_source s
            JOIN media_file f ON f.id = s.media_file_id
            WHERE s.message_id = ANY(CAST(:ids AS bigint[])) AND f.is_quarantined
            """
        ),
        {"ids": ids},
    ).all()
    return {int(row[0]) for row in rows}

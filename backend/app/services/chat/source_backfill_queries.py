"""SQL of the one-off that backfills derived-answer provenance (issue #1213).

Every statement works on a range of conversation ids ``(after, upto]``, so one batch is a fixed
number of statements however many conversations it covers, and each is served by
``ix_chat_message_conversation`` (``conversation_id, id``) and
``uq_chat_message_source_message_file``. All are idempotent: a second run over the same range
changes no row and reports zero. Nothing here commits.
"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.chat import SOURCE_STATE_WITHDRAWN
from app.services.chat.message_source_queries import SAFE_METADATA_SQL
from app.services.chat.message_source_queries import WITHDRAW_SET_SQL

_INHERIT_SQL = """
    INSERT INTO chat_message_source (message_id, media_file_id, cited)
    SELECT DISTINCT later.id, s.media_file_id, false
    FROM chat_message later
    JOIN chat_message earlier
      ON earlier.conversation_id = later.conversation_id
     AND earlier.id < later.id AND earlier.role = 'assistant'
    JOIN chat_message_source s
      ON s.message_id = earlier.id AND s.media_file_id IS NOT NULL
    WHERE later.role = 'assistant'
      AND later.conversation_id > :after AND later.conversation_id <= :upto
    ON CONFLICT (message_id, media_file_id) DO NOTHING
"""

_WITHDRAW_AFTER_SQL = """
    UPDATE chat_message later
    @WITHDRAW_SET@
    WHERE later.role = 'assistant' AND later.source_state IS DISTINCT FROM :state
      AND later.conversation_id > :after AND later.conversation_id <= :upto
      AND EXISTS (
          SELECT 1 FROM chat_message earlier
          WHERE earlier.conversation_id = later.conversation_id
            AND earlier.id < later.id AND earlier.role = 'assistant'
            AND earlier.source_state = :state
      )
""".replace("@WITHDRAW_SET@", WITHDRAW_SET_SQL)

_STRIP_METADATA_SQL = """
    UPDATE chat_message SET msg_metadata = @SAFE_METADATA@
    WHERE source_state = :state AND jsonb_typeof(msg_metadata) = 'object'
      AND conversation_id > :after AND conversation_id <= :upto
      AND msg_metadata IS DISTINCT FROM @SAFE_METADATA@
""".replace("@SAFE_METADATA@", SAFE_METADATA_SQL)


def conversation_sizes_after(db: Session, after_id: int, limit: int) -> list[tuple[int, int]]:
    """``(conversation id, message count)`` for the next ``limit`` conversations above ``after_id``.

    One statement: a primary key seek for the ids, and the count of each is an index-only read of
    ``ix_chat_message_conversation`` (the planner's own nested loop, not a query per row).
    """
    rows = db.execute(
        text(
            """
            SELECT c.id, (SELECT count(*) FROM chat_message m WHERE m.conversation_id = c.id)
            FROM (SELECT id FROM chat_conversation WHERE id > :after ORDER BY id LIMIT :n) AS c
            ORDER BY c.id
            """
        ),
        {"after": after_id, "n": limit},
    )
    return [(int(r[0]), int(r[1])) for r in rows]


def inherit_earlier_sources(db: Session, after_id: int, upto_id: int) -> int:
    """Link each assistant answer to the recordings every EARLIER answer of its conversation used.

    A superset of what the turn really replayed (history is a window and some answers were
    errors), which errs toward the stronger action. Returns the links added.
    """
    result = db.execute(text(_INHERIT_SQL), {"after": after_id, "upto": upto_id})
    return int(getattr(result, "rowcount", 0) or 0)


def withdraw_after_withdrawn(db: Session, after_id: int, upto_id: int) -> int:
    """Withdraw every assistant answer that follows an already-withdrawn one in its conversation.

    For erasures that ran before provenance was inherited: the erased answer kept only its
    ``withdrawn`` state (its source link went NULL with the file), and only an erasure writes
    that state. Returns the answers withdrawn.
    """
    result = db.execute(
        text(_WITHDRAW_AFTER_SQL),
        {
            "after": after_id,
            "upto": upto_id,
            "state": SOURCE_STATE_WITHDRAWN,
        },
    )
    return int(getattr(result, "rowcount", 0) or 0)


def strip_withdrawn_metadata(db: Session, after_id: int, upto_id: int) -> int:
    """Cut a withdrawn answer's ``msg_metadata`` to the count and timing keys it keeps.

    For answers withdrawn before the allow-list existed. Returns the rows changed.
    """
    result = db.execute(
        text(_STRIP_METADATA_SQL),
        {
            "after": after_id,
            "upto": upto_id,
            "state": SOURCE_STATE_WITHDRAWN,
        },
    )
    return int(getattr(result, "rowcount", 0) or 0)

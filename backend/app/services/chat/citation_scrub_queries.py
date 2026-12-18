"""Statements behind the chat citation scrub: the GIN probe and the two set-based rewrites.

One statement per function, the session first, nothing commits.
"""

from __future__ import annotations

from collections.abc import Collection

from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.models.chat import ChatMessage

_REWRITE_NAMING_SQL = text(
    """
    UPDATE chat_message SET citations = (
        SELECT COALESCE(jsonb_agg(c.value ORDER BY c.ordinality), '[]'::jsonb)
        FROM jsonb_array_elements(chat_message.citations) WITH ORDINALITY AS c
        WHERE (c.value ->> 'file_uuid') IS NULL
           OR NOT ((c.value ->> 'file_uuid') = ANY(:uuids))
    )
    WHERE jsonb_typeof(citations) = 'array'
      AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(chat_message.citations) AS e
        WHERE (e.value ->> 'file_uuid') = ANY(:uuids)
      )
    """
)

# A malformed ``file_uuid`` casts to NULL and is left alone: only a well-formed UUID with no
# ``media_file`` row is an orphan.
_REWRITE_ORPHANED_SQL = text(
    """
    UPDATE chat_message SET citations = (
        SELECT COALESCE(jsonb_agg(c.value ORDER BY c.ordinality), '[]'::jsonb)
        FROM jsonb_array_elements(chat_message.citations) WITH ORDINALITY AS c
        WHERE CASE WHEN (c.value ->> 'file_uuid') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (c.value ->> 'file_uuid')::uuid END IS NULL
           OR EXISTS (SELECT 1 FROM media_file m WHERE m.uuid = CASE WHEN (c.value ->> 'file_uuid') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (c.value ->> 'file_uuid')::uuid END)
    )
    WHERE jsonb_typeof(citations) = 'array'
      AND EXISTS (
        SELECT 1 FROM jsonb_array_elements(chat_message.citations) AS e
        WHERE CASE WHEN (e.value ->> 'file_uuid') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (e.value ->> 'file_uuid')::uuid END IS NOT NULL
          AND NOT EXISTS (SELECT 1 FROM media_file m WHERE m.uuid = CASE WHEN (e.value ->> 'file_uuid') ~* '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN (e.value ->> 'file_uuid')::uuid END)
      )
    """
)


def citations_name_any(db: Session, file_uuids: Collection[str]) -> bool:
    """Whether any chat message cites one of these files (JSONB ``@>``, served by the GIN index)."""
    return bool(
        db.scalar(
            select(
                exists().where(
                    or_(*(ChatMessage.citations.contains([{"file_uuid": u}]) for u in file_uuids))
                )
            )
        )
    )


def rewrite_citations_naming(db: Session, file_uuids: Collection[str]) -> int:
    """Drop every citation naming one of these files; returns the messages rewritten."""
    result = db.execute(_REWRITE_NAMING_SQL, {"uuids": [str(u) for u in file_uuids]})
    return int(getattr(result, "rowcount", 0) or 0)


def scrub_citation_chunk(db: Session, file_uuids: Collection[str]) -> int:
    """Probe through the GIN index, then rewrite only if some message cites one of the files.

    The UPDATE's own EXISTS scanned every message and matched nothing on 54 of 54 profiled
    calls (#1337), so the probe goes first.
    """
    if not citations_name_any(db, file_uuids):
        return 0
    return rewrite_citations_naming(db, file_uuids)


def rewrite_orphaned_citations(db: Session) -> int:
    """Drop every citation whose file has no ``media_file`` row; returns the messages rewritten."""
    return int(getattr(db.execute(_REWRITE_ORPHANED_SQL), "rowcount", 0) or 0)

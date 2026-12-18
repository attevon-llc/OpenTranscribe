"""Chat-citation reads and rewrites behind ``citation_scrub``.

Every function takes the caller's session and never commits. ``chat_message.citations`` is a
JSONB array with no foreign key to the file it quotes, so the scrub works by value:
the probe is answered by ``ix_chat_message_citations_gin`` (``jsonb_path_ops``, ``@>``).
"""

from sqlalchemy import text
from sqlalchemy.orm import Session

_NAMES_ANY_FILE = text(
    """
    SELECT EXISTS (
        SELECT 1
        FROM unnest(CAST(:uuids AS text[])) AS u(file_uuid)
        JOIN chat_message m
          ON m.citations @> jsonb_build_array(jsonb_build_object('file_uuid', u.file_uuid))
    )
    """
)

_REMOVE_NAMING_FILES = text(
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

_REMOVE_ORPHANED = text(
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


def citations_name_any_file(db: Session, file_uuids: list[str]) -> bool:
    """Whether any chat message cites one of these files: one statement, GIN-backed."""
    return bool(db.scalar(_NAMES_ANY_FILE, {"uuids": [str(u) for u in file_uuids]}))


def remove_citations_of_files(db: Session, file_uuids: list[str]) -> int:
    """Drop every citation entry naming one of these files; returns messages rewritten."""
    result = db.execute(_REMOVE_NAMING_FILES, {"uuids": [str(u) for u in file_uuids]})
    return int(getattr(result, "rowcount", 0) or 0)


def remove_orphaned_citations(db: Session) -> int:
    """Drop every citation whose file has no ``media_file`` row; returns messages rewritten."""
    result = db.execute(_REMOVE_ORPHANED)
    return int(getattr(result, "rowcount", 0) or 0)

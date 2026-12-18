"""Scrubbing chat citations that name destroyed files.

A persisted chat citation quotes the transcript it cites and has no foreign key back to the
file, so no cascade reaches it. :func:`scrub_chat_citations` runs inside a file destroy
(``files.file_cleanup_service.purge_media_file``); batch callers defer it to one
:func:`scrub_deferred_citations` call, and :func:`scrub_orphaned_citations` is the daily
recovery pass of ``chat.retention_sweep``.
"""

from sqlalchemy import exists
from sqlalchemy.orm import Session


def scrub_chat_citations(db: Session, file_uuids: list[str]) -> int:
    """Drop every persisted chat citation that names one of these files. Does not commit.

    A citation stores a verbatim ``snippet`` of the transcript it quotes (unmasked
    whenever the answering model was local — see ``chat/citations.build_citation``),
    plus the file's title and UUID, in ``chat_message.citations``: a copy of the
    recording's text in Postgres with **no foreign key back to the file**, so no
    cascade reaches it. Deleting the file used to leave every such quote readable
    in the conversation history and its export, in the deleting user's chats and in
    every other user's chat that cited a shared file.

    The WHOLE entry goes, not just ``snippet`` — the same decision
    ``api/endpoints/chat/citation_takedown.py`` records for quarantine: a title and a
    link still name the recording. ``message.content`` (the assistant's own prose) is
    left alone for the reason recorded there too; its ``[n]`` marker dangles.

    What happens to the PROSE derived from the file (keep and mark, withdraw on erasure, hide
    on takedown) and to a conversation whose scope died is the written policy in
    ``chat/derived_message_policy.py`` (issue #1213), applied by :func:`purge_media_file`.
    Scopes keep the dead UUIDs: an emptied scope means "every transcript I can access".

    Args:
        db: The caller's session; the UPDATE joins its transaction.
        file_uuids: UUIDs of the files being destroyed.

    Returns:
        Number of chat messages rewritten.
    """
    if not file_uuids:
        return 0
    from sqlalchemy import or_
    from sqlalchemy import select

    from app.models.chat import ChatMessage

    # Probe first, through the GIN index (JSONB ``@>`` via ``.contains``): the UPDATE's EXISTS
    # scanned every message and matched nothing on 54 of 54 profiled calls (#1337). One OR arm
    # per file, so a big batch is chunked rather than building an unbounded statement.
    rewritten = 0
    for start in range(0, len(file_uuids), _CITATION_PROBE_CHUNK):
        chunk = [str(u) for u in file_uuids[start : start + _CITATION_PROBE_CHUNK]]
        probe = select(
            exists().where(
                or_(*(ChatMessage.citations.contains([{"file_uuid": u}]) for u in chunk))
            )
        )
        if db.scalar(probe):
            rewritten += _rewrite_citations(db, chunk)
    return rewritten


#: File uuids per probe statement.
_CITATION_PROBE_CHUNK = 200


def _rewrite_citations(db: Session, file_uuids: list[str]) -> int:
    """The set-based UPDATE behind :func:`scrub_chat_citations`; only called once a probe hit."""
    from sqlalchemy import text

    result = db.execute(
        text(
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
        ),
        {"uuids": [str(u) for u in file_uuids]},
    )
    return int(getattr(result, "rowcount", 0) or 0)


def scrub_orphaned_citations(db: Session) -> int:
    """Drop every chat citation whose file no longer exists. Does not commit.

    The recovery half of the batched scrub (:func:`scrub_deferred_citations`): a batch
    caller scrubs AFTER its row deletes, so a process killed in between leaves citations
    naming destroyed files. This pass, run by the daily ``chat.retention_sweep``, finds
    them by the absence of the ``media_file`` row (trashed files keep their row, so their
    citations stay). Idempotent; a set-based pass, with the probe on ``media_file.uuid``.

    Returns:
        Number of chat messages rewritten.
    """
    from sqlalchemy import text

    # A malformed file_uuid casts to NULL and is left alone: only a well-formed UUID with no
    # media_file row is an orphan.
    result = db.execute(
        text(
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
    )
    return int(getattr(result, "rowcount", 0) or 0)


def scrub_deferred_citations(file_uuids: list[str]) -> int:
    """Run the one set-based citation scrub for a whole purge batch, in its own session.

    Callers that purge many files pass a shared list as ``defer_citation_scrub`` and call
    this once afterwards (in a ``finally``), so the ``chat_message`` scan happens once per
    batch instead of once per destroyed file (issue #1337, V7). The window this opens
    is a process kill between the last row delete and this call; the per-file path closed
    it by scrubbing inside the delete's transaction.
    """
    if not file_uuids:
        return 0
    from app.db.session_utils import session_scope

    with session_scope() as db:
        return scrub_chat_citations(db, file_uuids)

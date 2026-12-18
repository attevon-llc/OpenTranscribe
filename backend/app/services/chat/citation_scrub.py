"""Scrubbing chat citations that name destroyed files.

A persisted chat citation quotes the transcript it cites and has no foreign key back to the
file, so no cascade reaches it. :func:`scrub_chat_citations` runs inside a file destroy
(``files.file_cleanup_service.purge_media_file``); batch callers defer it to one
:func:`scrub_deferred_citations` call, and :func:`scrub_orphaned_citations` is the daily
recovery pass of ``chat.retention_sweep``.
"""

from sqlalchemy.orm import Session

from app.services.chat import citation_scrub_queries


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
    # Probe first, through the GIN index (JSONB ``@>``): the UPDATE's EXISTS scanned every
    # message and matched nothing on 54 of 54 profiled calls (#1337). One statement for any
    # number of files (unnest joined to the index), not one per chunk.
    if not citation_scrub_queries.citations_name_any_file(db, file_uuids):
        return 0
    return citation_scrub_queries.remove_citations_of_files(db, file_uuids)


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
    # A malformed file_uuid casts to NULL and is left alone: only a well-formed UUID with no
    # media_file row is an orphan.
    return citation_scrub_queries.remove_orphaned_citations(db)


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

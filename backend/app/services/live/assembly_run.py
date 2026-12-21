"""Turn a finished live session's segments into its recording (issue #69).

What ``live.assemble_archive`` does, with the task shell kept out: read the session, assemble the
parts into ``live/<file uuid>/audio.flac`` (the engine encodes it) with NO database session open (the object store is the
slow part), then point the file at it in one short transaction, delete the parts and start the
batch pass. The steps are safe to repeat (the task is ``acks_late``): assembly is deterministic,
attaching the same key is a no-op, a retry after the parts were deleted finds the assembled
object, and the session row records that the batch pass was dispatched.

A file that meanwhile got another recording (the browser's backup replaced the engine's archive)
is not touched; its parts are discarded.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import TYPE_CHECKING
from typing import Final

from app.core.exceptions import StorageError
from app.engine_client.errors import EngineMediaError
from app.models.live_session import CONTROL_STATES
from app.services.live import archive_assembly as assembly
from app.services.live import archive_recovery
from app.services.live import assembly_queries as aq
from app.services.live.archive_keys import archive_key
from app.services.storage.errors import STORAGE_UNAVAILABLE_ERRORS
from app.services.transcription.error_categorization_service import LIVE_RECORDING_FAILED_MESSAGE
from app.services.transcription.error_categorization_service import ErrorCategorizationService

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], AbstractContextManager["Session"]]

#: The outcomes, as the task reports them.
ASSEMBLED: Final = "assembled"
GONE: Final = "gone"
NOT_READY: Final = "not_ready"
NO_AUDIO: Final = "no_audio"
SUPERSEDED: Final = "superseded"
REFUSED: Final = "refused"
UNDER_TAKEDOWN: Final = "under_takedown"
IN_TRASH: Final = "in_trash"


def run(
    factory: SessionFactory,
    session_uuid: str,
    dispatch: Callable[[str], str],
    notify_failed: Callable[[int, int, str], None],
    *,
    assemble: Callable[[str, assembly.EngineReport | None], assembly.AssembledArchive] = (
        assembly.assemble
    ),
    delete_parts: Callable[[str, assembly.AssembledArchive], None] = assembly.delete_parts,
) -> str:
    """Assemble one session's archive and start its batch pass; returns the outcome.

    Args:
        factory: Opens a database session (committed on exit).
        session_uuid: The live session's public id.
        dispatch: Starts the batch pipeline for a file uuid.
        notify_failed: Tells the file's owner it failed: ``(user_id, file_id, message)``.
        assemble: The storage step (a seam for tests).
        delete_parts: Deletes the parts once the assembled object is confirmed.

    Raises:
        STORAGE_UNAVAILABLE_ERRORS: The store could not answer; the task retries the whole run.
        EngineUnavailableError: The engine could not encode now; the task retries too.
    """
    with factory() as db:
        target = aq.assembly_target(db, uuid_pkg.UUID(session_uuid))
    if target is None:
        return GONE
    if target.state in CONTROL_STATES:
        logger.warning("Live session %s is not over; nothing to assemble", session_uuid)
        return NOT_READY
    if target.quarantined:
        # D-046: no recording object (it would carry no quarantine tag) and no batch pass. The
        # parts stay; the release queues the assembly again (``takedown.release_restart``).
        logger.info("Live session %s not assembled: its file is under takedown", session_uuid)
        return UNDER_TAKEDOWN
    if target.trashed:
        # Owner ruling 2026-12-21: the parts stay; the restore queues the assembly
        # (``takedown.release_restart``), and so does the re-dispatch sweep after it.
        logger.info("Live session %s not assembled: its file is in the trash", session_uuid)
        return IN_TRASH
    key = archive_key(target.file_uuid)
    if target.storage_path and target.storage_path != key:
        archive_recovery.discard_parts(target.file_uuid)
        return SUPERSEDED
    try:
        result = assemble(target.file_uuid, assembly.EngineReport.from_json(target.archive))
    except assembly.NothingToAssembleError:
        # Only an engine that reported audio queues the assembly, so no segment is a loss.
        logger.error("Live session %s reported audio but none is stored", session_uuid)
        _fail(factory, target, notify_failed, {"assembly_error": True, "no_audio": True})
        return NO_AUDIO
    except (assembly.AssemblyError, EngineMediaError):
        logger.exception("Live session %s cannot be assembled", session_uuid)
        _fail(factory, target, notify_failed, {"assembly_error": True})
        return REFUSED
    with factory() as db:
        attached = aq.attach_assembled(
            db, target.media_file_id, key, result.size_bytes, assembly.RECORDING_CONTENT_TYPE
        )
        if attached:
            aq.merge_archive(db, target.session_id, _record(result))
    if not attached:
        archive_recovery.discard_engine_archive(target.file_uuid)
        return SUPERSEDED
    _delete_parts(delete_parts, target.file_uuid, result)
    if not (target.archive or {}).get("dispatched"):
        dispatch(target.file_uuid)
        with factory() as db:
            aq.merge_archive(db, target.session_id, {"dispatched": True})
    return ASSEMBLED


def _fail(
    factory: SessionFactory,
    target: aq.AssemblyTarget,
    notify_failed: Callable[[int, int, str], None],
    archive_fields: dict[str, object],
) -> None:
    """End for good: the session row says why, the file leaves ``PROCESSING`` and its owner is told.

    The parts stay, so the file page can still offer the browser's backup (``/recover``) and an
    operator can look at what the engine wrote.
    """
    failure = ErrorCategorizationService.classify_failure(LIVE_RECORDING_FAILED_MESSAGE)
    with factory() as db:
        aq.merge_archive(db, target.session_id, archive_fields)
        aq.mark_file_failed(
            db, target.media_file_id, failure.user_message, failure.retry_category.value
        )
    try:
        notify_failed(target.user_id, target.media_file_id, failure.user_message)
    except Exception:  # boundary: the state is committed; a lost notification must not undo it
        logger.warning(
            "Could not tell the owner that live session %s failed", target.session_id, exc_info=True
        )


def _record(result: assembly.AssembledArchive) -> dict[str, object]:
    """What the session row keeps of the assembled recording."""
    fields: dict[str, object] = {"object_key": result.object_key, "bytes": result.size_bytes}
    if result.pcm_sha256:
        fields["pcm_sha256"] = result.pcm_sha256
        fields["holes_filled"] = [list(h) for h in result.holes]
    if result.complete is not None:
        fields["complete"] = result.complete
    return fields


def _delete_parts(
    delete_parts: Callable[[str, assembly.AssembledArchive], None],
    file_uuid: str,
    result: assembly.AssembledArchive,
) -> None:
    """Best effort: the recording exists, so a failed delete is the orphan sweep's to finish."""
    try:
        delete_parts(file_uuid, result)
    except (*STORAGE_UNAVAILABLE_ERRORS, StorageError, assembly.AssemblyError):
        logger.warning("Could not delete the live parts of file %s", file_uuid, exc_info=True)

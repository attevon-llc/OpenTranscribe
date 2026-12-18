"""The terminal half of a cancellation: record a run as cancelled by its user.

Lives in ``services`` so the failure path (``transcription_retry``) can finish a cancelled
run without importing a task module; ``tasks.transcription.cancellation`` re-uses it for the
cooperative checkpoint.
"""

import logging

from app.core.enums import FileStatus
from app.core.task_cancellation import clear_cancel
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.models.media import MediaFile
from app.services.files.file_status import update_media_file_status
from app.services.notifications import transcription_notifications
from app.services.transcription.cancelled_run_queries import mark_task_cancelled
from app.services.transcription.transcription_retry import release_reservation

logger = logging.getLogger(__name__)


def owns_the_file(media_file: MediaFile, task_id: str) -> bool:
    """Whether ``task_id`` is still the run this file's status belongs to.

    Two ways a cancelled run can find the file no longer its to write, and both are reachable
    through documented product flows:

    * The file reached a terminal state on its own. A run that finished before the cancel
      landed is legitimately ``COMPLETED``; overwriting that with ``CANCELLED`` would discard a
      transcript the user has.
    * **A NEW run has claimed the file.** ``POST /files/{uuid}/reprocess`` cancels the active
      task and immediately dispatches a fresh pipeline (``api/endpoints/files/reprocess.py``),
      which stamps a new ``active_task_id`` and puts the file back to ``PROCESSING``. The old
      run's checkpoint then fires — potentially minutes later, mid-decode — and without this
      check it would mark the file ``CANCELLED`` and null out the *new* run's
      ``active_task_id``, killing a reprocess the user just asked for.

    ``active_task_id is None`` reads as "not superseded": the run's own terminal bookkeeping
    clears it, so the file is this run's to finish.
    """
    if media_file.status in (FileStatus.COMPLETED, FileStatus.ERROR, FileStatus.CANCELLED):
        return False
    active = media_file.active_task_id
    return active is None or str(active) == task_id


def finalize_cancelled_run(task_id: str, file_id: int, file_uuid: str, user_id: int) -> dict:
    """Record run ``task_id`` as cancelled by its user: the terminal half of a cancellation.

    Shared by the two ways a cancelled run can end (issue #1163): the cooperative checkpoint
    firing (:func:`finish_cancelled`), and the stage raising something else after the cancel
    was armed (``transcription_retry.finish_failed_run``, ``pipeline_error.on_pipeline_error``,
    ``postprocess``'s failure branch). A run whose cancel was requested is a cancellation no
    matter which exception ended it: a storage fetch torn down mid-read or a model error must
    not be reported to the user as a failure of their file, nor counted as one.

    **Status convention.** The run's ``Task`` row is written ``status="failed"`` with
    ``error_message`` :data:`CANCELLED_BY_USER`, as every cancel has been since before #823:
    there is no ``cancelled`` task status, and the Tasks UI, ``run_ownership`` and the
    recovery sweeps all treat ``failed`` as terminal. A cancelled run is told apart from a
    failed one by the file (``CANCELLED``, no ``error_category``, no ``last_error_message``)
    and by that message -- and by no error notification having been sent.

    Idempotent: a file already ``CANCELLED``/``COMPLETED``/``ERROR`` or owned by a newer run
    is left alone (see :func:`owns_the_file`), so this can run after a checkpoint, a failure
    handler and the chain's ``link_error`` for the same run without repeating anything.

    Returns:
        The chain payload ``finalize_transcription`` recognises as "stop here".
    """
    write_status = False
    with session_scope() as db:
        mark_task_cancelled(db, task_id)

        media_file = get_refreshed_object(db, MediaFile, file_id)
        if media_file is not None:
            write_status = owns_the_file(media_file, task_id)
            if write_status:
                media_file.active_task_id = None
                media_file.task_started_at = None
                media_file.cancellation_requested = False
                # A transient failure retried earlier in this run left its category behind;
                # a cancelled file carries none.
                media_file.error_category = None
        db.commit()

        if media_file is not None and write_status:
            # Through update_media_file_status, not a direct assignment: it carries the
            # quarantine/legal-hold gate (issue #824), and a cancelled file may well be one
            # that was quarantined mid-processing.
            update_media_file_status(db, file_id, FileStatus.CANCELLED)

        # Cloud-edition seam, identical to the failure path's: a run that ends without
        # producing a transcript must still fire the completion hook (success=False) so the
        # quota layer releases the reservation taken at dispatch. No-op in community.
        release_reservation(
            file_id=file_id,
            file_uuid=str(file_uuid),
            user_id=user_id,
            organization_id=media_file.organization_id if media_file else None,
            task_id=task_id,
            label="Cancellation",
        )

    # Outside the session on purpose (the package's session-lifetime rule): this reaches Redis
    # and opens its own session for the file metadata.
    if write_status:
        transcription_notifications.send_notification_via_redis(
            user_id, file_id, FileStatus.CANCELLED, "Processing cancelled", 0
        )

    clear_cancel(task_id)

    return {
        "status": "cancelled",
        "file_uuid": file_uuid,
        "file_id": file_id,
        "task_id": task_id,
    }

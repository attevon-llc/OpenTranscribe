"""Task-layer outcome for a user-cancelled transcription (issue #823).

``app/core/task_cancellation.py`` owns the SIGNAL (the Redis flag, the per-thread scope and
the checkpoint). This module owns what happens when that checkpoint fires inside a Celery
task, and it is deliberately **not** ``context.requeue_after_abort``:

======================  ==========================================  =========================
trigger                 outcome                                     why
======================  ==========================================  =========================
worker shutdown (#809)  ``Reject(requeue=True)`` — run it elsewhere  the work is still wanted
user cancel (#823)      :func:`finish_cancelled` — stop, for good    the user asked it to stop
======================  ==========================================  =========================

Requeueing a cancelled job would resurrect it on the next worker, so the UI would say
"Cancelled" and the file would then go back to processing — strictly worse than #823's original
symptom, where at least the *status* stayed put.

**The two-phase status machine.** ``cancel_active_task`` no longer flips the file straight to
``CANCELLED``; it arms the flag and moves the file to ``FileStatus.CANCELLING`` — a value the
enum, the API filter list, ``formatting_service`` ("Cancelling", ``status-cancelling``) and the
frontend's ``MediaFileStatus`` union have all carried since before this change and which
nothing had ever written. So:

* ``CANCELLING`` — "we asked it to stop", the honest state while the worker has not answered.
* ``CANCELLED`` — written HERE and only here, i.e. "it actually stopped". ``Task.completed_at``
  is the timestamp of the confirmed stop.

:func:`reconcile_cancellation` is what keeps ``CANCELLING`` from being a state a file can wedge
in — see its docstring for the one case it exists for and the trade it makes.
"""

from __future__ import annotations

import logging
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING

from app.core.celery import celery_app
from app.core.task_policy import OneShotTask
from app.db.session_utils import get_refreshed_object
from app.db.session_utils import session_scope
from app.models.media import FileStatus
from app.models.media import MediaFile
from app.models.media import Task
from app.services.transcription.cancelled_run import finalize_cancelled_run
from app.services.transcription.cancelled_run import owns_the_file
from app.services.transcription.cancelled_run_queries import CANCELLED_BY_USER
from app.utils.task_utils import TASK_STATUS_FAILED
from app.utils.task_utils import update_media_file_status

if TYPE_CHECKING:
    # Under TYPE_CHECKING only: `context` imports nothing from here, but keeping the runtime
    # import surface of this module to what it actually executes is what lets `core.py` import
    # `finish_cancelled` before `context` without an ordering question.
    from .context import TranscriptionContext

logger = logging.getLogger(__name__)

#: How long ``reconcile_cancellation`` waits before resolving a file the worker never answered
#: for.
#:
#: Derived from what the cooperative checkpoints actually bound, not picked:
#:
#: * A **queued** run stands down on pickup — ``_GpuStage.run entry`` and its siblings fire
#:   before the model is warmed, so this window only has to exceed normal queue wait.
#: * A **running** run stands down at the next checkpoint. The widest gap between two
#:   checkpoints is the diarization call itself, which is opaque and can run for minutes on a
#:   multi-hour file.
#:
#: 600 s comfortably covers the first and most of the second while keeping the state
#: observably terminal. ⚠️ It is a **bounded trade, not a guarantee**: if a diarization pass
#: outlives the window, this resolves the file to ``CANCELLED`` while the GPU is still inside
#: that call — i.e. the pre-#823 behaviour, now capped at ten minutes and logged at WARNING
#: instead of unbounded and silent. The work still stops at the next checkpoint, and
#: :func:`finish_cancelled` is idempotent when it gets there.
CANCEL_RECONCILE_DELAY_S = 600


def finish_cancelled(
    ctx: TranscriptionContext,
    task_id: str,
    file_uuid: str,
    cancelled: Exception,
    *,
    stage: str,
) -> dict:
    """Terminal handler for a ``TranscriptionCancelledError`` reaching the task layer (#823).

    THE single implementation, shared by every task that can reach a cooperative checkpoint —
    ``transcribe_gpu_task`` (``core.py``) and ``engine_job`` (``engine_task.py``) — for the
    same reason ``requeue_after_abort``
    is: a copy per task of a "do NOT travel the failure path, do NOT requeue" rule is one
    more chance for one of them to drift.

    Three things it must not do, each of which was a live wrong answer:

    * **Not ``_handle_transcription_failure``.** A cancel is not broken work; marking the file
      ERROR and pushing an error notification tells the user their file failed when they are
      the one who stopped it. The ``Task`` row is written inline here rather than through
      ``update_task_status`` for the same reason — that helper's terminal branch re-derives the
      file status from the task rows and lands on ``ERROR``, and it copies ``error_message``
      onto ``MediaFile.last_error_message``, which is for failures.
    * **Not ``Reject(requeue=True)``.** See the module docstring.
    * **Not a bare ``raise``.** Returning normally is what makes ``acks_late=True`` ack the
      message, which is precisely the goal: the job must not come back. The successor link in
      the chain (``finalize_transcription``) is dispatched by that normal return and no-ops on
      ``status == "cancelled"``, which is also what cleans up the temp audio.

    Idempotent: a file already ``CANCELLED``/``COMPLETED``/``ERROR`` is left alone, so a late
    checkpoint arriving after :func:`reconcile_cancellation` has resolved the file is a no-op
    rather than a second set of notifications.

    Args:
        ctx: The stage's ``TranscriptionContext`` (used for ``file_id``/``user_id``).
        task_id: The run that was cancelled — the key the flag was armed under.
        file_uuid: For the log line and the returned payload.
        cancelled: The ``TranscriptionCancelledError`` that reached the task layer, for the log.
        stage: Which leg stood down ("GPU transcription", "GPU diarization", ...). Named
            explicitly rather than derived, so the log says which leg stopped when several are
            draining at once.

    Returns:
        The chain payload ``finalize_transcription`` recognises as "stop here".
    """
    logger.info(
        "%s for file %s stood down for a user cancellation (%s) -- not requeueing",
        stage,
        file_uuid,
        cancelled,
    )
    return finalize_cancelled_run(task_id, ctx.file_id, file_uuid, ctx.user_id)


@celery_app.task(name="transcription.reconcile_cancellation", base=OneShotTask, ignore_result=True)
def reconcile_cancellation(file_id: int, task_id: str) -> dict:
    """Resolve a file left in ``CANCELLING`` because no worker ever confirmed the stop.

    Dispatched by ``cancel_active_task`` with ``countdown=CANCEL_RECONCILE_DELAY_S``. In the
    normal case it finds the file already ``CANCELLED`` (the checkpoint fired, seconds later)
    and does nothing; it exists for the case a checkpoint can never reach, namely a run whose
    worker died — or, on a ``--lite`` deployment, a run published into a queue nothing drains
    (issue #865). Without it ``CANCELLING`` would be a state a file can sit in indefinitely,
    and the existing stuck-file sweeps cannot help: they key on ``PROCESSING``.

    A no-op for any file that has since reached a terminal state on its own — a run that
    finished before the cancel landed is legitimately ``COMPLETED``, and overwriting that with
    ``CANCELLED`` would destroy a transcript the user has.

    ⚠️ It resolves to ``CANCELLED`` **without** proof the work stopped, and logs at WARNING
    saying so. See :data:`CANCEL_RECONCILE_DELAY_S` for why that trade is bounded and why it is
    still strictly better than the unbounded, silent version #823 was filed about.

    Args:
        file_id: The file whose cancellation is being reconciled.
        task_id: The run the cancellation was armed against.

    Returns:
        ``{"outcome": ...}`` — ``"confirmed"`` (a worker answered), ``"not_cancelling"`` (the
        file moved on), or ``"forced"`` (this task resolved it unconfirmed).
    """
    user_id: int | None = None
    outcome = "confirmed"

    with session_scope() as db:
        media_file = get_refreshed_object(db, MediaFile, file_id)
        if media_file is None:
            return {"outcome": "missing"}
        if media_file.status != FileStatus.CANCELLING:
            # Either finish_cancelled already ran (the common case) or the run reached a
            # terminal state of its own.
            confirmed = media_file.status == FileStatus.CANCELLED
            return {"outcome": "confirmed" if confirmed else "not_cancelling"}

        if not owns_the_file(media_file, task_id):
            # A reprocess re-dispatched while this file sat in CANCELLING — the status now
            # belongs to that run, not to this backstop. Same guard, same reason, as
            # finish_cancelled's.
            return {"outcome": "superseded"}

        user_id = int(media_file.user_id)
        outcome = "forced"
        logger.warning(
            "File %s is still CANCELLING %ds after the request — no worker confirmed the stop "
            "for task %s. Resolving to CANCELLED unconfirmed; if a stage is still running it "
            "will stand down at its next checkpoint (issue #823).",
            file_id,
            CANCEL_RECONCILE_DELAY_S,
            task_id,
        )

        task = db.query(Task).filter(Task.id == task_id).first()
        if task is not None and task.completed_at is None:
            task.status = TASK_STATUS_FAILED
            task.error_message = CANCELLED_BY_USER
            task.completed_at = datetime.now(UTC)
            task.updated_at = datetime.now(UTC)

        media_file.active_task_id = None
        media_file.task_started_at = None
        media_file.cancellation_requested = False
        db.commit()

        update_media_file_status(db, file_id, FileStatus.CANCELLED)

    if outcome == "forced" and user_id is not None:
        from app.services.notifications.transcription_notifications import (
            send_notification_via_redis,
        )

        send_notification_via_redis(
            user_id, file_id, FileStatus.CANCELLED, "Processing cancelled", 0
        )

    # ⚠️ The flag is deliberately LEFT ARMED. Clearing it here would let a stage that is still
    # running sail past its next checkpoint, finish, save segments and mark the file COMPLETED
    # — resurrecting the very job this task has just reported as cancelled. It expires on its
    # own TTL, and `finish_cancelled` clears it if the stage does reach a checkpoint.
    return {"outcome": outcome}

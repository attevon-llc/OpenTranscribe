"""The one write ``cancelled_run`` makes on a run's ``Task`` row."""

from datetime import UTC
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.media import Task
from app.utils.task_utils import TASK_STATUS_FAILED

#: Message recorded on the ``Task`` row, and the string the pre-#823 ``cancel_active_task``
#: already wrote. Kept identical so existing rows and new ones read the same in the Tasks UI.
CANCELLED_BY_USER = "Task cancelled by user"


def mark_task_cancelled(db: Session, task_id: str) -> None:
    """Write the run's ``Task`` row as ended by its user, with the confirmed-stop time.

    The row is ``status="failed"`` with :data:`CANCELLED_BY_USER`: there is no ``cancelled``
    task status, and the Tasks UI, ``run_ownership`` and the recovery sweeps all treat
    ``failed`` as terminal. A missing row is left alone.
    """
    task = db.query(Task).filter(Task.id == task_id).first()
    if task is not None:
        _stamp_cancelled(task)


def _stamp_cancelled(task: Task) -> None:
    task.status = TASK_STATUS_FAILED
    task.error_message = CANCELLED_BY_USER
    # The confirmed-stop timestamp: written only once the run has actually stopped, so
    # "when did it really stop" is answerable rather than inferred.
    task.completed_at = datetime.now(UTC)
    task.updated_at = datetime.now(UTC)


def mark_open_task_cancelled(db: Session, task_id: str) -> None:
    """:func:`mark_task_cancelled`, but only for a run that has no stop time yet.

    The reconcile backstop uses it: a run that already ended (confirmed by its own worker)
    keeps the stop time it was given.
    """
    task = db.query(Task).filter(Task.id == task_id).first()
    if task is not None and task.completed_at is None:
        _stamp_cancelled(task)

"""Task rows that a newer run of the same step has superseded (issue #1185).

A ``task`` row can stay ``pending`` / ``in_progress`` forever after a newer row of the same
``task_type`` for the same ``media_file_id`` has completed: a late writer from the superseded
run resurrects it. Recovery judges by file state and live work, and the file is completed with
nothing running, so it never acts; monitoring that counts long-running rows alerts for good.

This module is the single definition of that condition and of its resolution:

* ``task_row_supersede_queries.superseded_active_rows`` / ``count_superseded_active_rows`` — the predicate. The
  sweep acts on exactly these rows and the ``task_rows_superseded_active`` gauge counts exactly
  these rows, so an alert always names something the sweep can resolve.
* :func:`resolve_superseded_task_rows` — the sweep body, run first by ``system.health_check``.
* ``task_row_supersede_queries.supersede_active_siblings`` — the same resolution at row creation, so the database's
  one-active-row-per-file-step guard (``v448``) is met by the newer row replacing the older.

The migration ``v448_task_one_active_row_per_file_step`` applies the same two rules in SQL to
rows that already exist; keep the three in step.
"""

from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.services.jobs import task_row_supersede_queries as queries

logger = logging.getLogger(__name__)

#: Rows resolved per sweep. The rest are picked up by the next run; the backlog drains at
#: this rate and a healthy system never has any.
SWEEP_BATCH_SIZE = 500


def record_superseded(task_types: list[str]) -> None:
    """Count rows resolved as superseded. Best effort: a metric must never break the write."""
    try:
        from app.core.metrics import task_rows_superseded_total

        for task_type in task_types:
            task_rows_superseded_total.labels(task_type=task_type).inc()
    except (ImportError, ValueError) as exc:  # telemetry never fails the recovery it describes
        logger.debug("Could not record task_rows_superseded_total: %s", exc, exc_info=True)


def resolve_superseded_task_rows(db: Session, limit: int = SWEEP_BATCH_SIZE) -> dict[str, int]:
    """Fail every active row that a newer completed row of the same step has superseded.

    Two statements for the whole batch, whatever its size. Commits once. A file's
    ``active_task_id`` that still names a resolved row is cleared with it, as every other
    terminal write does, so the file does not look busy on account of a row that is no longer
    running.

    Returns:
        ``{"found": n, "resolved": m}``; ``resolved`` is lower than ``found`` only when a
        concurrent writer finished a row first.
    """
    rows = queries.superseded_active_rows(db, limit=limit)
    resolved = queries.fail_superseded_active_rows(db, [task_id for task_id, _, _ in rows])
    queries.clear_active_task_pointers(db, [task_id for task_id, _, _ in resolved])
    for task_id, task_type, reason in resolved:
        logger.warning(
            "Task row %s (%s) was still active after a newer run completed; marked failed: %s",
            task_id,
            task_type,
            reason,
        )
    db.commit()
    record_superseded([task_type for _, task_type, _ in resolved])
    return {"found": len(rows), "resolved": len(resolved)}

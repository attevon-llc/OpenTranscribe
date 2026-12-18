"""Copy-mode rebuild: move the live index into a new one with ``_reindex``, keeping the vectors.

A mapping-only change (a new field, a new analyzer) needs no new vectors, so re-embedding the
corpus from Postgres (``chunk_rebuild.begin_rebuild`` with ``kind="rebuild"``) would be pure
waste. A copy run creates the same versioned target, then ``POST _reindex`` moves every
document from the live index to it; the dirty-set catch-up, verify and atomic swap that follow
are the rebuild's, unchanged (``chunk_rebuild.swap``), plus a check that a sample of vectors arrived
(``chunk_rebuild_verify.vector_mismatches``).

- ``dest.pipeline`` is left unset, so the target's ``final_pipeline`` (``derived_fields.py``)
  fills the new fields while every other field, vectors included, is copied from ``_source``
  (https://docs.opensearch.org/latest/api-reference/document-apis/reindex/).
- The call runs with ``wait_for_completion=false``; the Celery poll task
  (``tasks/chunk_copy_task.py``) asks the tasks API
  (https://docs.opensearch.org/latest/api-reference/tasks/tasks/) and re-queues itself with a
  deadline, so no worker is held for the length of the copy and no request handler waits.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from app.services.opensearch_service import client as _client
from app.services.opensearch_service.client import OpenSearchUnavailableError
from app.services.search.chunk_rebuild_run import RebuildRun

logger = logging.getLogger(__name__)

#: Documents per scroll batch of the ``_reindex`` (vectors make a document large).
REINDEX_BATCH_SIZE = 500


class CopyState(StrEnum):
    """State of the copy that fills a new chunk index."""

    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


@dataclass(frozen=True)
class CopyProgress:
    """Where the ``_reindex`` task is. ``detail`` is for the log, never for a response."""

    state: CopyState
    created: int = 0
    total: int = 0
    detail: str | None = None


def _os() -> Any:
    client = _client.opensearch_client
    if client is None:
        raise OpenSearchUnavailableError("OpenSearch client unavailable")
    return client


def reindex_body(source: str, target: str) -> dict[str, Any]:
    """The ``_reindex`` body. ``conflicts: proceed`` is not set: a conflict is a failure here."""
    return {
        "source": {"index": source, "size": REINDEX_BATCH_SIZE},
        "dest": {"index": target, "op_type": "create"},
    }


def start_reindex(run: RebuildRun) -> str:
    """Start the background ``_reindex`` of a copy run and return its task id.

    Raises:
        OpenSearchException: the call failed.
    """
    response = _os().reindex(
        body=reindex_body(run.source_index, run.target_index),
        wait_for_completion=False,
        slices="auto",
        refresh=False,
    )
    task_id = str(response["task"])
    logger.info(
        "Copy rebuild %s: _reindex %s -> %s started as task %s",
        run.run_id,
        run.source_index,
        run.target_index,
        task_id,
    )
    return task_id


def interpret_task(task: dict[str, Any]) -> CopyProgress:
    """Read a tasks-API answer for a ``_reindex`` (pure).

    Done only when the task completed, reported no error or failure, and created every
    document it totalled.
    """
    if not task.get("completed"):
        status = (task.get("task") or {}).get("status") or {}
        return CopyProgress(
            CopyState.RUNNING,
            created=int(status.get("created") or 0),
            total=int(status.get("total") or 0),
        )
    if task.get("error"):
        return CopyProgress(CopyState.FAILED, detail=f"task error: {task['error']}")
    body = task.get("response") or {}
    total, created = int(body.get("total") or 0), int(body.get("created") or 0)
    failures = body.get("failures") or []
    if failures or body.get("timed_out"):
        return CopyProgress(
            CopyState.FAILED, created, total, f"{len(failures)} failure(s): {failures[:2]}"
        )
    if created != total:
        return CopyProgress(CopyState.FAILED, created, total, f"created {created} of {total}")
    return CopyProgress(CopyState.DONE, created, total)


def poll(task_id: str) -> CopyProgress:
    """Ask the tasks API about the ``_reindex``.

    Raises:
        OpenSearchException: the cluster could not be asked (the caller polls again).
    """
    return interpret_task(_os().tasks.get(task_id=task_id))


def cancel_reindex(task_id: str) -> None:
    """Ask the cluster to stop a ``_reindex`` that outlived its deadline."""
    _os().tasks.cancel(task_id=task_id)

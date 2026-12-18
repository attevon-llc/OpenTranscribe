"""Retry policy and recovery queries for transcript search indexing (issue #1182).

A completed transcript that never reaches the search index is invisible to the user and to
every downstream feature that reads the index. ``index_transcript_search_task`` therefore
retries over a long horizon instead of a fixed handful of attempts, and a periodic sweep
(``tasks/search_index_sweep_task``) re-dispatches whatever still slipped through. This module
holds the two shared halves: the backoff arithmetic and the "which files are not indexed"
query that both the sweep and the ``search_indexing_files_awaiting_reindex`` gauge use.

"Not indexed" is read from the ``search_indexing`` task rows in Postgres, not from OpenSearch:
it is one indexed query rather than a full-index aggregation, and it keeps working while the
cluster is the thing that is down. A file's state is its LATEST such row (by last update), so a
success after an earlier failure clears it.
"""

from __future__ import annotations

import secrets
from datetime import UTC
from datetime import datetime
from datetime import timedelta

from sqlalchemy.orm import Session

from app.core.config import settings
from app.services.search.index_retry_queries import count_awaiting_index
from app.services.search.index_retry_queries import files_awaiting_reindex

#: Beyond this exponent the cap has long since won; it only guards ``2 ** n`` overflow.
_MAX_EXPONENT = 30


def _nominal_delay(retries: int) -> int:
    base = max(1, int(settings.SEARCH_INDEX_RETRY_BASE_DELAY_S))
    cap = max(base, int(settings.SEARCH_INDEX_RETRY_MAX_DELAY_S))
    return int(min(cap, base * 2 ** min(max(retries, 0), _MAX_EXPONENT)))


def retry_delay_seconds(retries: int) -> int:
    """Seconds to wait before retry number ``retries`` (0-based): exponential, capped, jittered.

    "Equal jitter": half the nominal delay is fixed and half is random, so concurrent failures
    (a whole wave of files timing out together) spread out instead of retrying in lockstep,
    while the wait never collapses toward zero. ``secrets`` rather than ``random`` for the same
    reason ``indexing.bulk.BulkIndexMixin._retry_failed_docs`` uses it.
    """
    ceiling = _nominal_delay(retries)
    floor = ceiling // 2
    return floor + secrets.randbelow(ceiling - floor + 1)


def max_retry_attempts() -> int:
    """Number of retries that together span ``SEARCH_INDEX_RETRY_HORIZON_S``.

    Computed from the nominal (un-jittered) delays, so the horizon is a property of the
    configuration rather than of how the dice fell.
    """
    horizon = max(1, int(settings.SEARCH_INDEX_RETRY_HORIZON_S))
    total = 0
    attempts = 0
    while total < horizon:
        total += _nominal_delay(attempts)
        attempts += 1
    return attempts


def record_failure(reason: str) -> None:
    """Count a failed indexing attempt. ``reason``: retrying | exhausted | terminal | waiting."""
    from app.core.metrics import search_indexing_failures_total

    search_indexing_failures_total.labels(reason=reason).inc()


# A re-index of an old file is not "time until searchable"; drop anything older than this.
_MAX_READY_LATENCY_SECONDS = 24 * 3600


def record_search_ready(completed_at: datetime | None, now: datetime | None = None) -> None:
    """Observe seconds from the transcript being saved to indexing succeeding (#1232).

    Skipped when ``completed_at`` is unknown, in the future (clock skew), or older than a day
    (a manual reindex, not a first index).
    """
    if completed_at is None:
        return
    if completed_at.tzinfo is None:
        completed_at = completed_at.replace(tzinfo=UTC)
    seconds = ((now or datetime.now(UTC)) - completed_at).total_seconds()
    if not 0 <= seconds <= _MAX_READY_LATENCY_SECONDS:
        return
    from app.core.metrics import search_ready_latency_seconds

    search_ready_latency_seconds.observe(seconds)


def record_retry() -> None:
    """Count a scheduled indexing retry."""
    from app.core.metrics import search_indexing_retries_total

    search_indexing_retries_total.inc()


def _lookback_cutoff() -> datetime:
    return datetime.now(UTC) - timedelta(
        hours=max(1, int(settings.SEARCH_INDEX_SWEEP_LOOKBACK_HOURS))
    )


def find_files_awaiting_reindex(db: Session, *, limit: int) -> list[tuple[int, str, int]]:
    """Completed files whose search indexing failed for good or never ran.

    A file with a row still ``pending`` / ``in_progress`` is owned by a live attempt (or by
    task recovery if its worker died) and is left alone; so is one ``waiting`` for the
    embedder, which ``engine_roles.redrive`` re-queues once the role is ready.

    Returns:
        ``(file_id, file_uuid, user_id)`` tuples, oldest file first, at most ``limit``.
    """
    return files_awaiting_reindex(db, limit=limit, never_attempted_since=_lookback_cutoff())


def count_files_awaiting_index(db: Session) -> int:
    """How many completed files are not (yet) searchable.

    Failed, retrying, waiting for the embedder, or never indexed.
    """
    return count_awaiting_index(db, never_attempted_since=_lookback_cutoff())

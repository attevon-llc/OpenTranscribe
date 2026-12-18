r"""Retention of the OpenSearch audit indices ``audit-logs-YYYY.MM`` (issue #1132, R4).

``AUDIT_LOG_RETENTION_DAYS`` already prunes the Postgres audit tables (``tasks/audit_retention``,
the ``audit_prune`` SQL function). The audit TRAIL lives in one OpenSearch index per month
(``auth/audit_sink.audit_index_name``) and was never pruned. This module deletes a monthly index once
its month ENDED more than the retention ago: a month's index is never touched while any of its
events is younger than the retention.

Rules, each pinned by ``tests/unit/audit/test_audit_index_retention.py``:

* the floor (:data:`AUDIT_RETENTION_FLOOR_DAYS`) is enforced here again, so a wrong caller value
  can never delete a younger index; ``0`` (keep forever) deletes nothing;
* index names are parsed strictly (``^audit-logs-\d{4}\.\d{2}$``) and each deletion names ONE
  concrete index, never a wildcard (OpenSearch's delete-index API accepts patterns; a pattern in
  a delete is how a retention job takes the whole trail with it);
* a failed or unlistable index is reported and skipped, never raised: the Postgres pruning
  that runs beside it must not depend on the search cluster.

ISM (the OpenSearch Index State Management plugin) was considered and rejected: it ages an index
by its creation time, not by the end of the month it covers, it cannot honour the 365-day floor
and the environment value in one place, and a managed cluster may not run the plugin.
References: https://docs.opensearch.org/latest/api-reference/index-apis/delete-index/ and
https://docs.opensearch.org/latest/im-plugin/ism/index/.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from dataclasses import field
from datetime import UTC
from datetime import date
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.constants.audit import AUDIT_RETENTION_FLOOR_DAYS

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = logging.getLogger(__name__)

#: The only index names this module will ever delete.
INDEX_NAME = re.compile(r"^audit-logs-(\d{4})\.(\d{2})$")
#: Listing pattern (a read; never used to delete).
LIST_PATTERN = "audit-logs-*"
_REQUEST_TIMEOUT_SECONDS = 30
#: What a client call raises when the cluster is unreachable, refuses or times out.
_CLUSTER_ERRORS = (OpenSearchException, OSError)


@dataclass
class IndexPruneResult:
    """What one run did. Names only: an index name is a month, never personal data."""

    listed: int = 0
    deleted: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    #: The cluster could not be asked (None means it was).
    error: str | None = None


def first_day_of(name: str) -> date | None:
    """The first day of the month an index covers, or None for any other name."""
    match = INDEX_NAME.fullmatch(name)
    if match is None:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), 1)
    except ValueError:  # month 00 or 13
        return None


def month_end(first_day: date) -> date:
    """The first day of the NEXT month: the instant the covered month is over."""
    return date(first_day.year + (first_day.month == 12), first_day.month % 12 + 1, 1)


def expired_index_names(names: Iterable[str], keep_days: int, now: datetime) -> list[str]:
    """Indices whose month ended more than ``keep_days`` ago (floor enforced; 0 keeps all)."""
    if keep_days <= 0:
        return []
    cutoff = now - timedelta(days=max(keep_days, AUDIT_RETENTION_FLOOR_DAYS))
    expired = []
    for name in names:
        first = first_day_of(name)
        if first is None:
            continue
        ended = datetime(*month_end(first).timetuple()[:3], tzinfo=UTC)
        if ended <= cutoff:
            expired.append(name)
    return sorted(set(expired))


def build_client() -> Any:
    """An OpenSearch client with a bounded request time and no library retries."""
    from opensearchpy import OpenSearch

    from app.core.opensearch_auth import opensearch_connection_kwargs

    return OpenSearch(
        **opensearch_connection_kwargs(
            timeout=_REQUEST_TIMEOUT_SECONDS, max_retries=0, retry_on_timeout=False
        )
    )


def prune_audit_indices(
    client: Any, keep_days: int, now: datetime | None = None
) -> IndexPruneResult:
    """Delete the expired monthly audit indices, one explicit name per call. Never raises."""
    result = IndexPruneResult()
    if keep_days <= 0:
        return result
    try:
        rows = client.cat.indices(index=LIST_PATTERN, format="json", h="index")
    except _CLUSTER_ERRORS as exc:
        logger.warning("audit index retention: could not list indices (%s)", type(exc).__name__)
        result.error = type(exc).__name__
        return result
    names = [str(row["index"]) for row in rows]
    result.listed = len(names)
    for name in expired_index_names(names, keep_days, now or datetime.now(UTC)):
        try:
            client.indices.delete(index=name)
            result.deleted.append(name)
        except _CLUSTER_ERRORS as exc:
            logger.warning(
                "audit index retention: could not delete %s (%s)", name, type(exc).__name__
            )
            result.failed.append(name)
    return result

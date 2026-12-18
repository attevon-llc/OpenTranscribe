"""The OpenSearch sink of the audit trail.

Client construction, the index mapping, ensure-index, single-document and bulk
delivery with their retry classes, and the fallback file. ``AuditLogger``
(``auth/audit.py``) decides what an event is and where its line goes; it hands
the event here from the request path (``_record_in_sink``) and from the outbox
relay (``deliver_many``). Every message goes to the named logger ``"audit"``,
the handler ``AuditLogger`` configures.
"""

from __future__ import annotations

import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.core.config import settings

if TYPE_CHECKING:
    from opensearchpy import OpenSearch

#: Writer-client limits. Indexing runs synchronously inside the request that produced
#: the event, so a slow OpenSearch must cost the request at most this long, once —
#: not the library's 10 s default multiplied by its retries (issue #997). A write
#: that misses the deadline goes to the fallback file like any other failure.
_AUDIT_WRITE_TIMEOUT_SECONDS = 2

#: The relay's client is off the request thread, so it may wait for one bulk answer: a batch of
#: ``AUDIT_OUTBOX_BATCH_SIZE`` documents is one request, and a timeout would resend all of them.
_AUDIT_BULK_TIMEOUT_SECONDS = 10

#: Item statuses of a bulk answer that mean "try this event again later".
_RETRYABLE_ITEM_STATUSES = frozenset({429, 500, 502, 503, 504})


def audit_index_name(at: datetime | None = None) -> str:
    """The monthly index an event belongs in: the month of ``at`` (default: now)."""
    return f"audit-logs-{(at or datetime.now(UTC)).strftime('%Y.%m')}"


@dataclass(frozen=True)
class DeliveryResult:
    """What the sink did with one event of a batch: sent, exists, rejected or retry."""

    outcome: str
    error: str | None = None


class AuditSinkUnavailableError(RuntimeError):
    """The audit sink could not take an event now; a later attempt may succeed."""


#: Fields added for content governance (#1277). A pre-existing index gets them through
#: ``put_mapping``; a new month's index is created with every property below.
_TYPED_FIELDS = ("resource_type", "resource_uuid", "tenant_scope", "event_id")

AUDIT_PROPERTIES: dict[str, Any] = {
    "timestamp": {"type": "date"},
    "event_type": {"type": "keyword"},
    "outcome": {"type": "keyword"},
    "user_id": {"type": "integer"},
    "target_user_id": {"type": "integer"},
    "organization_id": {"type": "integer"},
    "username": {"type": "keyword"},
    "source_ip": {"type": "ip"},
    "user_agent": {"type": "text"},
    "request_id": {"type": "keyword"},
    "error_code": {"type": "keyword"},
    "resource_type": {"type": "keyword"},
    "resource_uuid": {"type": "keyword"},
    "tenant_scope": {"type": "keyword"},
    # The document id, repeated as a sortable field: the read path's paging tiebreaker.
    "event_id": {"type": "keyword"},
    "details": {"type": "object", "enabled": True},
}


def _event_time(event: dict[str, Any]) -> datetime | None:
    """The event's own timestamp, or None when it has none that parses."""
    try:
        return datetime.fromisoformat(str(event["timestamp"]))
    except (KeyError, ValueError):
        return None


class AuditSink:
    """Delivers audit events to OpenSearch, with the fallback file behind it."""

    def __init__(self) -> None:
        """Create the sink; clients are built on first use."""
        self._logger = logging.getLogger("audit")
        self._opensearch_client: OpenSearch | None = None
        self._drain_client: OpenSearch | None = None
        # Indices this process has already seen exist (or created). Keyed by the
        # monthly index name, so a new month is checked exactly once.
        self._known_indices: set[str] = set()

    def _build_client(self, timeout: int) -> OpenSearch | None:
        """A client with no library retries and ``timeout`` seconds per request, or None."""
        from opensearchpy import OpenSearch

        from app.core.opensearch_auth import opensearch_connection_kwargs

        try:
            return OpenSearch(
                **opensearch_connection_kwargs(
                    timeout=timeout, max_retries=0, retry_on_timeout=False
                )
            )
        except (OpenSearchException, OSError, ValueError) as e:
            self._logger.warning(f"Failed to initialize OpenSearch client: {e}", exc_info=True)
            return None

    def _get_opensearch_client(self) -> OpenSearch | None:
        """The request-thread writer client (short timeout), created once."""
        if not settings.AUDIT_LOG_TO_OPENSEARCH:
            return None
        if self._opensearch_client is None:
            self._opensearch_client = self._build_client(_AUDIT_WRITE_TIMEOUT_SECONDS)
        return self._opensearch_client

    def _get_drain_client(self) -> OpenSearch | None:
        """The relay's bulk client (longer timeout, never used on a request), created once."""
        if not settings.AUDIT_LOG_TO_OPENSEARCH:
            return None
        if self._drain_client is None:
            self._drain_client = self._build_client(_AUDIT_BULK_TIMEOUT_SECONDS)
        return self._drain_client

    def _write_fallback_log(self, event: dict) -> None:
        """Write audit event to fallback file when OpenSearch is unavailable.

        Creates the directory structure if it doesn't exist and appends
        the event as a JSON line to the fallback file.

        Args:
            event: The audit event dictionary to write.
        """
        try:
            fallback_path = Path(settings.AUDIT_LOG_FALLBACK_PATH)
            fallback_path.parent.mkdir(parents=True, exist_ok=True)

            # Append event as JSON line
            with fallback_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(event, default=str, ensure_ascii=False) + "\n")
        except (OSError, ValueError) as e:
            self._logger.error(f"Failed to write to audit fallback log: {e}", exc_info=True)

    def _index_to_opensearch(self, event: dict) -> None:
        """Index audit event to OpenSearch."""
        client = self._get_opensearch_client()
        if client is None:
            # OpenSearch client not available, use fallback if enabled
            if settings.AUDIT_LOG_FALLBACK_ENABLED:
                self._logger.warning("OpenSearch client unavailable, using fallback file logging")
                self._write_fallback_log(event)
            return

        index_name = audit_index_name()
        try:
            self._ensure_index(client, index_name)
            event_id = uuid.uuid4().hex
            client.index(index=index_name, id=event_id, body={**event, "event_id": event_id})
        except (OpenSearchException, OSError) as e:
            # Forget the index: if it was deleted underneath us, the next write
            # re-creates it with the proper mapping instead of trusting the cache.
            self._known_indices.discard(index_name)
            # A 400 is the document itself being refused (a field type clash): it will never
            # index, so the event is OUT of the searchable trail for good, not delayed. That is
            # an ERROR an operator must see, not a transient WARNING.
            rejected = getattr(e, "status_code", None) == 400
            log = self._logger.error if rejected else self._logger.warning
            log(
                f"Failed to index audit event {event.get('event_type')} to OpenSearch"
                f"{' (document rejected; it is only in the fallback file)' if rejected else ''}: {e}",
                exc_info=True,
            )
            # Use fallback logging if enabled
            if settings.AUDIT_LOG_FALLBACK_ENABLED:
                self._logger.warning("Using fallback file logging for audit event")
                self._write_fallback_log(event)

    def _ensure_index(self, client: Any, index_name: str) -> None:
        """Create *index_name* with the audit mapping unless this process knows it exists.

        Checked once per index per process rather than before every document: the
        HEAD round trip it replaces was the dominant cost of an audited request.
        No lock around the round trip: while OpenSearch is slow, a lock would queue
        every request thread behind one another's timeout. Two threads racing on a
        brand-new month at worst both check, which is harmless.
        """
        if index_name in self._known_indices:
            return
        if not client.indices.exists(index=index_name):
            client.indices.create(
                index=index_name,
                body={
                    "mappings": {"properties": AUDIT_PROPERTIES},
                    "settings": {
                        "number_of_shards": 1,
                        "number_of_replicas": 0,
                    },
                },
            )
        else:
            self._add_typed_fields(client, index_name)
        self._known_indices.add(index_name)

    def _add_typed_fields(self, client: Any, index_name: str) -> None:
        """Add the #1277 keyword fields to an index created before they existed.

        Once per index per process. If dynamic mapping already typed one of them (an event
        carrying it was indexed before this ran), OpenSearch refuses the change: that is
        logged and the index keeps working, because the next month's index is created with
        the right mapping.
        """
        try:
            client.indices.put_mapping(
                index=index_name,
                body={"properties": {k: AUDIT_PROPERTIES[k] for k in _TYPED_FIELDS}},
            )
        except OpenSearchException as e:
            self._logger.warning(
                f"Could not add typed content-audit fields to {index_name}: {e}. "
                "Filtering by them is unreliable in this index until next month's.",
                exc_info=True,
            )

    def _bulk_create(self, docs: dict[str, dict[str, Any]]) -> dict[str, DeliveryResult]:
        from opensearchpy import helpers

        client = self._get_drain_client()
        if client is None:
            raise AuditSinkUnavailableError("OpenSearch audit client unavailable")
        indices = {event_id: audit_index_name(_event_time(doc)) for event_id, doc in docs.items()}
        try:
            for index_name in set(indices.values()):
                self._ensure_index(client, index_name)
            actions = [
                {
                    "_op_type": "create",
                    "_index": indices[event_id],
                    "_id": event_id,
                    "_source": {**doc, "event_id": event_id},
                }
                for event_id, doc in docs.items()
            ]
            answers = list(
                helpers.streaming_bulk(
                    client,
                    actions,
                    chunk_size=len(actions),
                    raise_on_error=False,
                    raise_on_exception=True,
                    max_retries=0,
                )
            )
        except Exception as e:
            self._known_indices.difference_update(indices.values())
            raise AuditSinkUnavailableError(f"{type(e).__name__}: {e}") from e
        results: dict[str, DeliveryResult] = {}
        for ok, answer in answers:
            (item,) = answer.values()
            status = int(item.get("status", 0))
            if ok:
                results[str(item["_id"])] = DeliveryResult("sent")
            elif status == 409:
                results[str(item["_id"])] = DeliveryResult("exists")
            else:
                error = f"HTTP {status}: {item.get('error')}"
                kind = "retry" if status in _RETRYABLE_ITEM_STATUSES else "rejected"
                results[str(item["_id"])] = DeliveryResult(kind, error[:500])
        return results

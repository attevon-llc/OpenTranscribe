"""Audit-log read path: the org-admin visibility clause and the OpenSearch query.

Shared by the super-admin (global) and org-admin (tenant-scoped) read and export endpoints, so
the query and its tenant-isolation clause live in exactly one place.
Rendering an export is ``auth/audit_export.py``; writing events is ``auth/audit.py``.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.auth.audit_cursor import decode_cursor
from app.auth.audit_cursor import encode_cursor
from app.core.config import settings

if TYPE_CHECKING:
    from opensearchpy import OpenSearch


_MAX_RESULT_WINDOW = 10_000  # OpenSearch's default index.max_result_window
_TOTAL_CAP = 10_000  # `total` counts exactly up to here, then stays at the cap


def _build_audit_opensearch_client() -> OpenSearch | None:
    """Construct an OpenSearch client for audit-log reads (None on failure)."""
    from opensearchpy import OpenSearch

    from app.core.opensearch_auth import opensearch_connection_kwargs

    try:
        return OpenSearch(**opensearch_connection_kwargs())
    except (OpenSearchException, OSError, ValueError) as e:
        logging.getLogger("audit").warning(
            f"Failed to build audit OpenSearch client: {e}", exc_info=True
        )
        return None


def build_org_scope_clause(scope_org_id: int, scope_user_ids: list[int] | None) -> dict[str, Any]:
    """Build the org-admin visibility clause for the audit-log query.

    Visible to an admin of ``scope_org_id``:
      * events STAMPED with the org (``organization_id == scope_org_id``) —
        including events with ``user_id`` NULL (e.g. failed logins against an
        org surface), which the member-id filter alone could never show; and
      * **legacy-window** events: events written before org stamping existed
        (or by writers with no tenant context, e.g. local login) carry no
        ``organization_id`` field. Those are attributed via the org's member
        user-ids instead. This preserves pre-v372 visibility, with a known
        limitation that shrinks as stamping coverage grows: a SHARED member's
        un-stamped activity from another context is visible to every org that
        member belongs to (exactly the pre-v372 behavior). An event stamped
        with a DIFFERENT org is never visible here — the must_not/exists split
        is exhaustive. Events that carry ``tenant_scope`` (every content and governance
        event since #1277) are excluded from this branch: they name the resource's own
        tenant, so a ``personal`` one is never an org's, whoever acted.

    Extracted so tests can pin the exact filter body without a cluster.
    """
    legacy_branch: dict[str, Any] = {
        "bool": {
            "must_not": [
                {"exists": {"field": "organization_id"}},
                # A personal-scope resource event carries no organization_id by design; it
                # must never be attributed to an org through its actor (issue #1277, F5).
                {"exists": {"field": "tenant_scope"}},
            ]
        }
    }
    if scope_user_ids is not None:
        legacy_branch["bool"]["filter"] = [{"terms": {"user_id": scope_user_ids}}]
    return {
        "bool": {
            "should": [
                {"term": {"organization_id": scope_org_id}},
                legacy_branch,
            ],
            "minimum_should_match": 1,
        }
    }


def _build_must_clauses(
    *,
    start_date: datetime | None,
    end_date: datetime | None,
    event_type: str | None,
    user_id: int | None,
    target_user_id: int | None,
    outcome: str | None,
    resource_type: str | None,
    resource_uuid: str | None,
    scope_user_ids: list[int] | None,
    scope_org_id: int | None,
) -> list[dict[str, Any]]:
    """The filter and tenant-scope clauses of the audit query."""
    must_clauses: list[dict[str, Any]] = []
    if start_date:
        must_clauses.append({"range": {"timestamp": {"gte": start_date.isoformat()}}})
    if end_date:
        must_clauses.append({"range": {"timestamp": {"lte": end_date.isoformat()}}})
    if event_type:
        must_clauses.append({"term": {"event_type": event_type}})
    if user_id is not None:
        must_clauses.append({"term": {"user_id": user_id}})
    if target_user_id is not None:
        must_clauses.append({"term": {"target_user_id": target_user_id}})
    if outcome:
        must_clauses.append({"term": {"outcome": outcome}})
    if resource_type:
        must_clauses.append({"term": {"resource_type": resource_type}})
    if resource_uuid:
        must_clauses.append({"term": {"resource_uuid": resource_uuid}})
    if scope_org_id is not None:
        # Org-admin scope: org-stamped events OR legacy member-attributed.
        must_clauses.append(build_org_scope_clause(scope_org_id, scope_user_ids))
    elif scope_user_ids is not None:
        # Member-only scope (pre-org callers): events acted by the members.
        must_clauses.append({"terms": {"user_id": scope_user_ids}})
    return must_clauses


def query_audit_logs(
    *,
    start_date: datetime | None = None,
    end_date: datetime | None = None,
    event_type: str | None = None,
    user_id: int | None = None,
    target_user_id: int | None = None,
    outcome: str | None = None,
    resource_type: str | None = None,
    resource_uuid: str | None = None,
    scope_user_ids: list[int] | None = None,
    scope_org_id: int | None = None,
    limit: int = 100,
    cursor: str | None = None,
    index_pattern: str = "audit-logs-*",
) -> dict[str, Any]:
    """Query the OpenSearch audit-log indices with optional scoping.

    Shared by the super-admin (global) and org-admin (member-scoped) read
    endpoints so the query logic lives in exactly one place.

    Args:
        start_date: Lower bound of the timestamp range filter.
        end_date: Upper bound of the timestamp range filter.
        event_type: Equality filter on the event type.
        user_id: Equality filter on the ACTOR.
        outcome: Equality filter on the event outcome.
        target_user_id: equality filter on the ERASED/AFFECTED SUBJECT (issue
            #443/#828) — a distinct field from ``user_id``, added once every
            administrative emitter agreed on which field means what. "Everything
            done TO user X" is this filter, not ``user_id``; "everything user X
            did" is ``user_id``. Applied the same way as ``user_id`` — an
            additional ``must`` clause — so it can only NARROW whatever
            ``scope_user_ids``/``scope_org_id`` already admit, never widen it.
        resource_type: Equality filter on the typed resource kind (issue #1277). Like
            ``target_user_id`` it only NARROWS the scope, never widens it.
        resource_uuid: Equality filter on the typed resource id (issue #1277): "everything that
            happened to this file". It only NARROWS the scope, never widens it.
        scope_user_ids: when provided (without ``scope_org_id``), restrict
            results to events whose ``user_id`` is in this set. An **empty**
            list returns no results (a removed/empty org sees nothing) rather
            than everything.
        scope_org_id: org-admin tenant scope (issue #262a). When provided, the
            visibility rule becomes: events stamped ``organization_id ==
            scope_org_id`` (including user_id-NULL events such as failed
            logins) OR legacy events with NO org stamp whose ``user_id`` is in
            ``scope_user_ids`` — see :func:`build_org_scope_clause` for the
            legacy-window semantics. Events stamped with another org are never
            returned.
        limit: Maximum number of log entries returned.
        cursor: opaque token from a previous page's ``next_cursor`` (already validated by the
            route; a bad one raises ``InvalidAuditCursorError`` here too). ``None`` is the first page.
        index_pattern: the indices to read. Only an integration test changes it, to read a
            throwaway index instead of the deployment's own audit history.

    Returns:
        ``{"logs": [...], "total": int, "next_cursor": str | None, "limit": int}`` (``total`` is
        counted up to 10,000 only; ``next_cursor`` is ``None`` on the last page) or
        ``{"error": str, "logs": [], "total": 0}`` when audit-to-OpenSearch is
        disabled or the query fails.
    """
    if not settings.AUDIT_LOG_TO_OPENSEARCH:
        return {
            "error": "Audit log querying requires AUDIT_LOG_TO_OPENSEARCH=true",
            "logs": [],
            "total": 0,
        }

    if scope_org_id is None and scope_user_ids is not None and len(scope_user_ids) == 0:
        # Member-only scope with no members — nothing is visible. (With an org
        # scope, org-stamped events remain visible even for an empty member set.)
        return {"logs": [], "total": 0, "next_cursor": None, "limit": limit}

    search_after = decode_cursor(cursor) if cursor else None

    client = _build_audit_opensearch_client()
    if client is None:
        return {
            "error": "An internal error occurred while querying audit logs.",
            "logs": [],
            "total": 0,
        }

    try:
        must_clauses = _build_must_clauses(
            start_date=start_date,
            end_date=end_date,
            event_type=event_type,
            user_id=user_id,
            target_user_id=target_user_id,
            outcome=outcome,
            resource_type=resource_type,
            resource_uuid=resource_uuid,
            scope_user_ids=scope_user_ids,
            scope_org_id=scope_org_id,
        )
        query = {
            "query": {"bool": {"must": must_clauses}} if must_clauses else {"match_all": {}},
            # Total order: `event_id` is a keyword copy of the document id (sorting on `_id`
            # itself needs fielddata, off by default), unique per event, so equal timestamps
            # cannot split or repeat across a page boundary. Events written before `event_id`
            # existed have none and sort last within their timestamp: legacy events that share
            # a millisecond can tie, so a page boundary landing between them may skip or repeat
            # one. Accepted for pre-upgrade history.
            "sort": [
                {"timestamp": {"order": "desc"}},
                {"event_id": {"order": "desc", "missing": "_last"}},
            ],
            # The extra row says whether another page exists; `size` may not pass
            # index.max_result_window, which the export's full-cap request would otherwise hit.
            "size": min(limit + 1, _MAX_RESULT_WINDOW),
            "track_total_hits": max(limit + 1, _TOTAL_CAP),
        }
        if search_after is not None:
            query["search_after"] = search_after

        response = client.search(index=index_pattern, body=query)
        # `_id` is the only stable row identity (the documents carry none); the UI keys rows on it.
        hits = response["hits"]["hits"]
        page = hits[:limit]
        logs = [{**hit["_source"], "id": hit["_id"]} for hit in page]
        total = response["hits"]["total"]["value"]
        if limit + 1 > _MAX_RESULT_WINDOW:
            # No room for the extra row (only the export asks for this much, never with a
            # cursor), so fall back on the exact total.
            has_more = len(hits) == limit and total > limit
        else:
            has_more = len(hits) > limit
        next_cursor = encode_cursor(page[-1]["sort"]) if page and has_more else None
        return {"logs": logs, "total": total, "next_cursor": next_cursor, "limit": limit}
    except OpenSearchException as e:
        logging.getLogger("audit").error(f"Error querying audit logs: {e}", exc_info=True)
        return {
            "error": "An internal error occurred while querying audit logs.",
            "logs": [],
            "total": 0,
        }

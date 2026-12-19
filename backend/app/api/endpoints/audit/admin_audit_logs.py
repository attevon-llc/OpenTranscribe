"""Admin reporting and audit-log routes (FedRAMP AU-2/AU-3)."""

import logging
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from sqlalchemy import false as sa_false
from sqlalchemy.orm import Session

from app.api.audit_paging import audit_cursor_param
from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.auth import get_current_admin_user
from app.api.response_docs import json_download_response
from app.auth.password_aging import password_expiry_cutoff
from app.core.config import settings
from app.db.base import get_db
from app.models.user import User
from app.services.accounts.user_queries import count_user_accounts
from app.services.accounts.user_queries import get_user_by_uuid
from app.services.audit.audit_public_ids import with_public_ids
from app.services.auth.mfa_queries import count_totp_enabled

# No basicConfig here — this module is imported via the API router before
# configure_logging() runs; a default root handler would double every log line.
logger = logging.getLogger(__name__)

router = APIRouter()


# ============== Reporting ==============


@router.get("/reports/account-status")
def get_account_status_report(
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_admin_user),
) -> dict[str, int]:
    """Account status summary for compliance reporting."""
    # Consolidate 3 User COUNT queries into 1 using FILTER clauses.
    # The expiry cutoff comes from the password policy rather than a local
    # timedelta(PASSWORD_MAX_AGE_DAYS): this report reimplemented the rule that
    # password_policy already owns, so with PASSWORD_POLICY_ENABLED=false it kept
    # reporting expired passwords that nothing would ever act on. A None cutoff
    # means expiry is not enforced, so nothing is expired.
    expiry_threshold = password_expiry_cutoff()
    expired_filter = User.password_changed_at < expiry_threshold if expiry_threshold else sa_false()
    user_row = count_user_accounts(db, expired_filter)

    # MFA is a separate table, so one more query
    mfa_enabled = count_totp_enabled(db)

    total = user_row.total
    active = user_row.active

    return {
        "total_users": total,
        "active_users": active,
        "inactive_users": total - active,
        "mfa_enabled_users": mfa_enabled,
        "password_expired_users": user_row.pwd_expired,
    }


# ============== Audit Logs (FedRAMP AU-2/AU-3) ==============


@router.get("/audit-logs")
def get_audit_logs(
    start_date: datetime | None = Query(None, description="Start date for log query"),
    end_date: datetime | None = Query(None, description="End date for log query"),
    event_type: str | None = Query(None, description="Filter by event type"),
    user_uuid: UUID | None = Query(None, description="Filter by the actor's uuid"),
    target_user_uuid: UUID | None = Query(
        None, description="Filter by the affected/erased subject's uuid"
    ),
    outcome: str | None = Query(None, description="Filter by outcome"),
    limit: int = Query(default=100, le=1000, description="Maximum results"),
    cursor: str | None = Depends(audit_cursor_param),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> dict[str, Any]:
    """Query audit logs with filtering. Super admin only (global, all tenants).

    Org-admins get a tenant-scoped view of the same data at
    ``GET /org-admin/audit-logs`` (see ``endpoints/org_admin.py``).

    ``user_uuid`` filters by the ACTOR who performed the action; ``target_user_uuid``
    filters by the SUBJECT the action was performed on (e.g. the erased user in a
    GDPR erasure) — see issue #443/#828 for the actor/subject convention. An unknown
    uuid matches nothing. Each event names people and its organization by uuid
    (``user_uuid``, ``target_user_uuid``, ``organization_uuid``), never the integer keys
    the append-only index stores (BE-10).

    Note: This endpoint queries OpenSearch if audit logging to OpenSearch is
    enabled. If OpenSearch is not available, returns an error message.
    """
    from app.auth.audit_query import query_audit_logs

    actor = get_user_by_uuid(db, user_uuid) if user_uuid is not None else None
    target = get_user_by_uuid(db, target_user_uuid) if target_user_uuid is not None else None
    if (user_uuid is not None and actor is None) or (
        target_user_uuid is not None and target is None
    ):
        return {"logs": [], "total": 0, "next_cursor": None, "limit": limit}
    result = query_audit_logs(
        start_date=start_date,
        end_date=end_date,
        event_type=event_type,
        user_id=int(actor.id) if actor is not None else None,
        target_user_id=int(target.id) if target is not None else None,
        outcome=outcome,
        limit=limit,
        cursor=cursor,
    )
    if result.get("logs"):
        result = {**result, "logs": with_public_ids(db, result["logs"])}
    return result


@router.get(
    "/audit-logs/export",
    response_class=Response,
    responses=json_download_response("The audit events as a download.", "text/csv"),
)
def export_audit_logs(
    request: Request,
    export_format: str = Query("csv", description="Export format (csv or json)"),
    start_date: datetime | None = Query(None, description="Start date for export"),
    end_date: datetime | None = Query(None, description="End date for export"),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_active_superuser),
) -> Response:
    """Export audit logs for compliance reporting. Super admin only (all tenants).

    Reads through ``query_audit_logs`` and renders with ``api/audit_export``: the same two
    pieces the organization admin's export uses, so the columns and the CSV neutralisation
    are one implementation. Capped at ``AUDIT_EXPORT_MAX_ROWS`` newest events;
    ``X-Export-Truncated`` says when that cut something off. The export is itself audited.
    """
    from app.api.audit_export import audit_export_response
    from app.auth.audit import audit_logger
    from app.auth.audit_events import AuditEventType
    from app.auth.audit_events import AuditOutcome
    from app.auth.audit_query import query_audit_logs
    from app.core.constants.audit import AUDIT_EXPORT_MAX_ROWS
    from app.middleware.audit import get_request_context

    if export_format not in ("csv", "json"):
        raise HTTPException(status_code=400, detail="Format must be csv or json")

    # Check if OpenSearch audit logging is enabled
    if not settings.AUDIT_LOG_TO_OPENSEARCH:
        raise HTTPException(
            status_code=400,
            detail="Audit log export requires AUDIT_LOG_TO_OPENSEARCH=true",
        )

    result = query_audit_logs(start_date=start_date, end_date=end_date, limit=AUDIT_EXPORT_MAX_ROWS)
    if "error" in result:
        logger.error("Error exporting audit logs: %s", result["error"])
        raise HTTPException(
            status_code=500,
            detail="An internal error occurred. Please try again.",
        )

    logs = with_public_ids(db, result["logs"])
    truncated = result["next_cursor"] is not None
    ctx_info = get_request_context(request)
    audit_logger.log(
        event_type=AuditEventType.AUDIT_EXPORT,
        outcome=AuditOutcome.SUCCESS,
        user_id=int(current_user.id),
        username=str(current_user.email),
        source_ip=ctx_info["source_ip"],
        user_agent=ctx_info["user_agent"],
        details={
            "scope": "platform",
            "format": export_format,
            "rows": len(logs),
            "truncated": truncated,
        },
    )
    return audit_export_response(
        logs, export_format, filename_prefix="audit-logs", truncated=truncated
    )

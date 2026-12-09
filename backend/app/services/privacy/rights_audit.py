"""Audit events of exports and data subject requests (issue #1132).

Ids and codes only: never a name, a message, a response note or a file title. ``user_id`` is who
acted and ``target_user_id`` whose data it is, so an administrator's action on someone else's data
is attributed to both (``auth/audit.py``, issue #443). An event is org-stamped when the object
belongs to an organization, so it appears in that organization's audit log.
"""

from __future__ import annotations

from typing import Any

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.models.data_subject_request import DataSubjectRequest
from app.models.privacy_export import PrivacyExport


def _log(
    event: AuditEventType,
    *,
    actor_id: int | None,
    target_user_id: int | None,
    organization_id: int | None,
    ip: str | None,
    user_agent: str | None,
    details: dict[str, Any],
) -> None:
    audit_logger.log(
        event_type=event,
        outcome=AuditOutcome.SUCCESS,
        user_id=actor_id,
        target_user_id=target_user_id,
        organization_id=organization_id,
        source_ip=ip,
        user_agent=user_agent,
        details=details,
    )


def export_requested(
    export: PrivacyExport, *, actor_id: int, ip: str | None, user_agent: str | None, created: bool
) -> None:
    """``privacy.export.requested``: a person or an administrator asked for an archive."""
    _log(
        AuditEventType.PRIVACY_EXPORT_REQUESTED,
        actor_id=actor_id,
        target_user_id=int(export.user_id),
        organization_id=export.organization_id,
        ip=ip,
        user_agent=user_agent,
        details={"export_uuid": str(export.uuid), "scope": export.scope, "created": created},
    )


def export_downloaded(
    export: PrivacyExport, *, actor_id: int, ip: str | None, user_agent: str | None
) -> None:
    """``privacy.export.downloaded``: a download link for the archive was issued."""
    _log(
        AuditEventType.PRIVACY_EXPORT_DOWNLOADED,
        actor_id=actor_id,
        target_user_id=int(export.user_id),
        organization_id=export.organization_id,
        ip=ip,
        user_agent=user_agent,
        details={"export_uuid": str(export.uuid), "scope": export.scope},
    )


def dsr_received(
    row: DataSubjectRequest, *, actor_id: int | None, ip: str | None, user_agent: str | None
) -> None:
    """``privacy.dsr.received``: a request was recorded."""
    _log(
        AuditEventType.PRIVACY_DSR_RECEIVED,
        actor_id=actor_id,
        target_user_id=row.subject_user_id,
        organization_id=row.organization_id,
        ip=ip,
        user_agent=user_agent,
        details={"request_uuid": str(row.uuid), "kind": row.kind, "channel": row.channel},
    )


def dsr_status_change(
    row: DataSubjectRequest,
    *,
    previous_status: str,
    actor_id: int | None,
    ip: str | None,
    user_agent: str | None,
    changes: list[str],
) -> None:
    """``privacy.dsr.status_change``: a request moved, was extended, or was linked.

    ``changes`` names what changed (``status``, ``extension``, ``export_link``, ...); the new
    status and outcome are codes.
    """
    _log(
        AuditEventType.PRIVACY_DSR_STATUS_CHANGE,
        actor_id=actor_id,
        target_user_id=row.subject_user_id,
        organization_id=row.organization_id,
        ip=ip,
        user_agent=user_agent,
        details={
            "request_uuid": str(row.uuid),
            "kind": row.kind,
            "from": previous_status,
            "to": row.status,
            "outcome": row.outcome,
            "changes": changes,
        },
    )


def self_erasure_requested(
    *, user_id: int, ledger_uuid: str, ip: str | None, user_agent: str | None
) -> None:
    """``admin.user.delete`` (``gdpr_self_erasure_requested``): the request shortcut scheduled it.

    The same event, with the same ``details``, the self-service erasure route writes: an erasure
    scheduled through a data subject request must leave the same trace as one scheduled directly.
    """
    audit_logger.log(
        event_type=AuditEventType.ADMIN_USER_DELETE,
        outcome=AuditOutcome.SUCCESS,
        user_id=user_id,
        target_user_id=user_id,
        source_ip=ip,
        user_agent=user_agent,
        details={"action": "gdpr_self_erasure_requested", "ledger_uuid": ledger_uuid},
    )

"""Rows of exports and data subject requests as the wire shapes of ``schemas/privacy_rights``.

Both builders take a whole page and read what the page names in one query per kind (never one per
row): profile uuids for exports, linked objects for requests.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC
from datetime import datetime

from sqlalchemy.orm import Session

from app.models.data_subject_request import DataSubjectRequest
from app.models.privacy_export import PrivacyExport
from app.schemas.privacy_rights import DsrOut
from app.schemas.privacy_rights import ExportOut
from app.services.privacy import dsr_link_queries
from app.services.privacy import dsr_service
from app.services.privacy import export_collect_queries


def _export_out(export: PrivacyExport, profiles: dict) -> ExportOut:
    # model_validate checks scope and status against the schema's Literals at run time.
    return ExportOut.model_validate(
        {
            "uuid": export.uuid,
            "scope": export.scope,
            "status": export.status,
            "profile_uuid": profiles.get(export.speaker_profile_id),
            "counts": {str(k): int(v) for k, v in (export.counts or {}).items()},
            "size_bytes": export.size_bytes,
            "sha256": export.sha256,
            "error_code": export.error_code,
            "created_at": export.created_at,
            "finished_at": export.finished_at,
            "expires_at": export.expires_at,
        }
    )


def export_outs(db: Session, exports: Sequence[PrivacyExport]) -> list[ExportOut]:
    """A page of exports with their profile uuids (one query for the page)."""
    profiles = export_collect_queries.profile_uuids(
        db, sorted({int(e.speaker_profile_id) for e in exports if e.speaker_profile_id})
    )
    return [_export_out(e, profiles) for e in exports]


def dsr_outs(
    db: Session, rows: Sequence[DataSubjectRequest], now: datetime | None = None
) -> list[DsrOut]:
    """A page of requests with what they link to (at most six queries, whatever the page size)."""
    moment = now or datetime.now(UTC)
    links = dsr_link_queries.links_for(db, rows)
    exports = {
        eid: out
        for eid, out in zip(
            links.exports, export_outs(db, list(links.exports.values())), strict=True
        )
    }
    return [
        DsrOut.model_validate(
            {
                "uuid": r.uuid,
                "kind": r.kind,
                "status": r.status,
                "channel": r.channel,
                "subject_user_uuid": r.subject_user_uuid,
                "subject_reference": r.subject_reference,
                "profile_uuid": links.profiles.get(r.speaker_profile_id or 0),
                "requested_by_user_uuid": links.users.get(r.requested_by_user_id or 0),
                "handled_by_user_uuid": links.users.get(r.handled_by_user_id or 0),
                "message": r.message,
                "received_at": r.received_at,
                "due_at": r.due_at,
                "extended_due_at": r.extended_due_at,
                "extension_reason": r.extension_reason,
                "effective_due_at": dsr_service.effective_due(r),
                "overdue": dsr_service.is_overdue(r, moment),
                "completed_at": r.completed_at,
                "outcome": r.outcome,
                "response_note": r.response_note,
                "export": exports.get(r.privacy_export_id or 0),
                "erasure_ledger_uuid": links.ledgers.get(r.erasure_ledger_id or 0),
                "consent_record_uuid": links.records.get(r.consent_record_id or 0),
            }
        )
        for r in rows
    ]

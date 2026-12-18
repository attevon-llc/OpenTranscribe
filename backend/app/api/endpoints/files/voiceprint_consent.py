"""``PATCH /files/{uuid}/voiceprint-consent``: the owner's per-file voice identification choice.

Owner only (organization administrators restrict through organization policy, not per file). A
file the caller does not own, or cannot see, is a 404. Refused under a support grant. Moving to
``declined`` commits the state FIRST (that is what stops new voiceprints), then queues the
two-pass purge of the file's existing voiceprints.
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy.orm import Session

from app.api.consent_errors import consent_http_error
from app.api.deps_context import RequestContext
from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.rate_limit import get_directory_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.db.base import get_db
from app.models.user import User
from app.schemas.file_consent import FileVoiceprintConsent
from app.schemas.file_consent import FileVoiceprintConsentUpdate
from app.services.files.file_availability import is_unavailable
from app.services.files.file_route_queries import get_owned_file_by_uuid
from app.services.holds.hold_guard import hold_state
from app.services.holds.hold_guard import refusal_detail
from app.services.privacy import consent_service
from app.services.privacy import file_consent
from app.services.privacy import policy_admin
from app.services.privacy.notices import NoticeError
from app.services.privacy.notices import NoticeRef
from app.services.privacy.policy import clear_write_backstop_cache

logger = logging.getLogger(__name__)

router = APIRouter()


@router.patch(
    "/{file_uuid}/voiceprint-consent",
    response_model=FileVoiceprintConsent,
    dependencies=[Depends(refuse_under_support_grant)],
    responses={
        404: {"description": "No such file, or not the caller's, or the file is quarantined."},
        409: {
            "description": (
                "The file is under a legal hold, or the consent notice is missing or not the one "
                "in force (consent_notice_required, consent_notice_outdated)."
            )
        },
        503: {"description": "The state was saved but the purge could not be queued."},
    },
)
@limiter.shared_limit(
    get_directory_rate_limit(), scope="file-voiceprint-consent", key_func=user_or_ip_key
)
def set_file_voiceprint_consent(
    file_uuid: UUID,
    body: FileVoiceprintConsentUpdate,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> FileVoiceprintConsent:
    """Record the owner's choice for one file; ``declined`` also deletes its voiceprints."""
    current_user: User = ctx.user
    row = get_owned_file_by_uuid(db, file_uuid, current_user.id)
    if row is None or is_unavailable(row):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")

    # Refused before anything is written: a held file's voiceprints are kept, so recording
    # "declined" would promise a deletion that cannot happen. Release the hold, then retry.
    hold = hold_state(db, int(row.id))
    if hold.held:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=refusal_detail(
                hold,
                reveal_uuids=False,
                message=(
                    "refused: the file is under an active legal hold, so its voiceprints "
                    "cannot be changed or deleted. Release the hold, then retry."
                ),
            ),
        )

    notice = None
    if body.state == "granted":
        ref = body.notice
        try:
            notice = consent_service.notice_for_file_grant(
                db, NoticeRef(ref.key, ref.version, ref.sha256) if ref is not None else None
            )
        except (NoticeError, consent_service.ConsentError) as exc:
            raise consent_http_error(exc) from exc
    change = file_consent.change_state(db, row, body.state, int(current_user.id), notice=notice)
    file_id = int(row.id)
    db.commit()
    clear_write_backstop_cache()

    source_ip, user_agent = _get_client_info(request)
    if change.changed:
        audit_logger.log(
            event_type=AuditEventType.PRIVACY_FILE_CONSENT_CHANGE,
            outcome=AuditOutcome.SUCCESS,
            user_id=current_user.id,
            username=str(current_user.email),
            source_ip=source_ip,
            user_agent=user_agent,
            details={
                "file_id": file_id,
                "from": change.previous,
                "to": change.current,
                "via": "owner",
            },
        )

    purge_task_id: str | None = None
    # Also when unchanged: a repeated 'declined' is how a client retries a purge that was lost.
    if body.state == "declined":
        try:
            purge_task_id = file_consent.start_opt_out_purge(
                db,
                file_id,
                actor_user_id=int(current_user.id),
                actor_username=str(current_user.email),
                source_ip=source_ip,
                user_agent=user_agent,
            )
        except policy_admin.PurgeNotQueuedError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=(
                    "Voice identification is off for this file, but deleting its existing "
                    "voiceprints could not be queued. Repeat the request to retry."
                ),
            ) from exc

    return FileVoiceprintConsent(
        state=body.state,
        previous_state=change.previous,
        changed=change.changed,
        purge_task_id=purge_task_id,
        reprocess_to_create_voiceprints=(body.state == "granted" and change.previous == "declined"),
        consent_record_uuid=change.record_uuid,
    )

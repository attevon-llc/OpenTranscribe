"""``/privacy/profiles``: withdraw consent for, and restrict, a speaker profile (issue #1132).

Both routes are for the profile's owner, an administrator of its organization, or the platform
role where it reaches; anyone else gets a 404. Neither is available under a support-access grant.
Withdrawing deletes the profile's voiceprints (a ``profile`` purge); restricting keeps them but
stops matching and updating. Deleting a profile is ``DELETE /speaker-profiles/profiles/{uuid}``.
Contract and error codes: ``app.schemas.profile_privacy``.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import get_current_context
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.db.base import get_db
from app.schemas.profile_privacy import ProfileRestriction
from app.schemas.profile_privacy import ProfileRestrictionUpdate
from app.schemas.profile_privacy import WithdrawConsentAccepted
from app.schemas.profile_privacy import WithdrawConsentRequest
from app.services.access.request_context import RequestContext
from app.services.privacy import profile_lifecycle
from app.services.privacy.policy_admin import PurgeNotQueuedError
from app.services.privacy.profile_authority import require_manageable_profile

router = APIRouter()


@router.post(
    "/{profile_uuid}/withdraw-consent",
    response_model=WithdrawConsentAccepted,
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        503: {
            "description": (
                "The purge could not be queued. Consent IS withdrawn and recorded; repeat the "
                "call to queue the purge again."
            )
        }
    },
)
def withdraw_profile_consent(
    profile_uuid: UUID,
    body: WithdrawConsentRequest,
    request: Request,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> WithdrawConsentAccepted:
    """Withdraw consent for a profile and delete its voiceprints (the person's own decision)."""
    profile = require_manageable_profile(db, profile_uuid, ctx)
    source_ip, user_agent = _get_client_info(request)
    try:
        outcome = profile_lifecycle.withdraw(
            db,
            profile,
            actor=ctx.user,
            request=request,
            source_ip=source_ip,
            user_agent=user_agent,
        )
    except PurgeNotQueuedError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Consent is withdrawn, but the deletion could not be queued. Repeat the request.",
        ) from exc
    return WithdrawConsentAccepted(
        consent_record_uuid=UUID(outcome.consent_record_uuid),
        purge_task_id=outcome.purge_task_id,
    )


@router.put("/{profile_uuid}/restriction", response_model=ProfileRestriction)
def put_profile_restriction(
    profile_uuid: UUID,
    body: ProfileRestrictionUpdate,
    request: Request,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ProfileRestriction:
    """Restrict (Art. 18) or release a profile: it is kept, but no longer matched or updated."""
    profile = require_manageable_profile(db, profile_uuid, ctx)
    restricted_at = profile_lifecycle.set_restricted(
        db, profile, restricted=body.restricted, actor=ctx.user, request=request
    )
    return ProfileRestriction(restricted=restricted_at is not None, restricted_at=restricted_at)

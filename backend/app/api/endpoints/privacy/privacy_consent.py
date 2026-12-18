"""Consent notices and consent records (issue #1132, lane L3).

Routers, mounted in ``api/router.py``:

* ``user_router`` (``/privacy``, any signed-in user): the notices in force (``GET /notices``), a
  person's own consent for a speaker profile (``GET`` and ``POST /consent/profiles/{uuid}``,
  ``GET /consent/me``). A profile that is not the caller's to manage is a 404. Withdrawing is the
  profile lifecycle's route (``POST /privacy/profiles/{uuid}/withdraw-consent``).
* ``notices_admin_router`` (``/admin/privacy-notices``, super_admin): set or clear the operator's
  own text for a notice. Under ``/admin``, so a support-access grant is refused by prefix.
* ``admin_consent_router`` (``/admin/privacy/consent``) and ``org_admin_consent_router``
  (``/org-admin/privacy/consent``, capability ``org.defaults``): who has consented, cursor-paged.
  The platform list is instance-wide only in a single-tenant deployment (a profile name is
  tenant content).

Every shipped text is a template, not legal advice; counsel to review. Contract and error codes:
``app.schemas.privacy_consent``.
"""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy.orm import Session

from app.api.consent_errors import consent_http_error
from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.deps_context import require_org_admin
from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.auth import get_current_active_user
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.organizations.org_admin import org_id_of
from app.api.rate_limit import get_directory_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.db.base import get_db
from app.db.keyset import InvalidCursorError
from app.db.keyset import decode_id_cursor
from app.models.user import User
from app.schemas.privacy_consent import ConsentRecordOut
from app.schemas.privacy_consent import MyConsentSummaryOut
from app.schemas.privacy_consent import NoticeOut
from app.schemas.privacy_consent import NoticeOverrideIn
from app.schemas.privacy_consent import ProfileConsentGrantIn
from app.schemas.privacy_consent import ProfileConsentOut
from app.schemas.privacy_consent import ProfileConsentPage
from app.schemas.privacy_consent import ProfileConsentState
from app.services.access.platform_access import TenancyMode
from app.services.access.request_context import RequestContext
from app.services.privacy import consent_admin
from app.services.privacy import consent_service
from app.services.privacy import notices
from app.services.privacy import profile_access_log
from app.services.privacy.notices import NoticeRef
from app.services.privacy.profile_authority import require_manageable_profile

user_router = APIRouter()
notices_admin_router = APIRouter()

SuperAdmin = Annotated[User, Depends(get_current_active_superuser)]


def _out(notice: notices.Notice) -> NoticeOut:
    return NoticeOut(
        key=notice.key,
        version=notice.version,
        sha256=notice.sha256,
        title=notice.title,
        purpose=notice.purpose,
        markdown=notice.markdown,
        source=notice.source,
        locale=notice.locale,
    )


def _audit_notice_change(
    request: Request, actor: User, notice: notices.Notice, action: str
) -> None:
    source_ip, user_agent = _get_client_info(request)
    audit_logger.log(
        event_type=AuditEventType.PRIVACY_NOTICE_CHANGE,
        outcome=AuditOutcome.SUCCESS,
        user_id=actor.id,
        username=str(actor.email),
        source_ip=source_ip,
        user_agent=user_agent,
        details={
            "notice": notice.key,
            "action": action,
            "version": notice.version,
            "sha256": notice.sha256,
        },
    )


@user_router.get("/notices", response_model=list[NoticeOut])
def list_notices(
    db: Session = Depends(get_db),
    _user: User = Depends(get_current_active_user),
) -> list[NoticeOut]:
    """Every consent notice in force: the operator's text where set, else the shipped template."""
    return [_out(n) for n in notices.effective_notices(db)]


@notices_admin_router.put(
    "/{key}",
    response_model=NoticeOut,
    responses={
        404: {"description": "unknown_notice."},
        409: {"description": "version_exists: that version was already served with other text."},
        422: {"description": "invalid_notice: empty or over its bounds."},
    },
)
def put_notice(
    key: str,
    body: NoticeOverrideIn,
    request: Request,
    actor: SuperAdmin,
    db: Session = Depends(get_db),
) -> NoticeOut:
    """Replace the text of a notice with the operator's own. Audited as privacy.notice.change."""
    try:
        notice = notices.set_override(db, key, body.version, body.markdown)
    except notices.NoticeError as exc:
        raise consent_http_error(exc) from exc
    _audit_notice_change(request, actor, notice, "set")
    return _out(notice)


@notices_admin_router.delete(
    "/{key}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={404: {"description": "unknown_notice."}},
)
def delete_notice(
    key: str, request: Request, actor: SuperAdmin, db: Session = Depends(get_db)
) -> Response:
    """Go back to the shipped template. Audited as privacy.notice.change."""
    try:
        notice = notices.clear_override(db, key)
    except notices.NoticeError as exc:
        raise consent_http_error(exc) from exc
    _audit_notice_change(request, actor, notice, "clear")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- profile consent -------------------------------------------------------------------------

org_admin_consent_router = APIRouter()
admin_consent_router = APIRouter()

ProfileCtx = Annotated[RequestContext, Depends(get_current_context)]
NoGrant = Depends(refuse_under_support_grant)
CursorQuery = Annotated[str | None, Query(description="Opaque cursor from next_cursor.")]
LimitQuery = Annotated[int | None, Query(ge=1, le=100)]


def _cursor(value: str | None) -> int | None:
    try:
        return decode_id_cursor(value)
    except InvalidCursorError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail={"code": "invalid_cursor"}
        ) from exc


@user_router.get(
    "/consent/profiles/{profile_uuid}",
    response_model=ProfileConsentOut,
    dependencies=[NoGrant],
    responses={404: {"description": "No such profile, or not the caller's to manage."}},
)
def get_profile_consent(
    profile_uuid: UUID,
    request: Request,
    ctx: ProfileCtx,
    db: Session = Depends(get_db),
    cursor: CursorQuery = None,
    limit: LimitQuery = None,
) -> ProfileConsentOut:
    """A profile's consent state, the current record and its history (newest first)."""
    profile = require_manageable_profile(db, profile_uuid, ctx)
    view = consent_admin.profile_consent_view(
        db, profile, int(ctx.user.id), after_id=_cursor(cursor), limit=limit
    )
    profile_access_log.record_profile_view(
        db,
        request,
        actor=ctx.user,
        profile=profile,
        surface=profile_access_log.SURFACE_CONSENT,
        bypass=ctx.bypass,
    )
    return view


@user_router.post(
    "/consent/profiles/{profile_uuid}/grant",
    response_model=ConsentRecordOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=[NoGrant],
    responses={
        404: {"description": "No such profile, or not the caller's to manage."},
        409: {"description": "consent_notice_outdated, or profile_restricted."},
        422: {"description": "invalid_consent_method."},
    },
)
@limiter.shared_limit(
    get_directory_rate_limit(), scope="privacy-consent-grant", key_func=user_or_ip_key
)
def grant_profile_consent_route(
    profile_uuid: UUID,
    body: ProfileConsentGrantIn,
    request: Request,
    response: Response,
    ctx: ProfileCtx,
    db: Session = Depends(get_db),
) -> ConsentRecordOut:
    """Record the consent of the person a profile stands for, against the notice they saw."""
    profile = require_manageable_profile(db, profile_uuid, ctx)
    try:
        grant = consent_service.grant_profile_consent(
            db,
            profile,
            purpose=body.purpose,
            method=body.method,
            notice_ref=NoticeRef(body.notice.key, body.notice.version, body.notice.sha256),
            lawful_basis=body.lawful_basis,
            evidence_reference=body.evidence_reference,
            actor_user_id=int(ctx.user.id),
            # Not the owner, yet let in: an organization or platform administrator.
            actor_is_admin=int(profile.user_id) != int(ctx.user.id),
        )
    except (notices.NoticeError, consent_service.ConsentError) as exc:
        raise consent_http_error(exc) from exc
    out = consent_admin.record_out(grant.record, int(ctx.user.id))
    organization_id = profile.organization_id
    audit_details = {
        "profile_uuid": str(profile.uuid),
        "record_uuid": str(grant.record.uuid),
        "purpose": grant.record.purpose,
        "method": grant.record.method,
        "lawful_basis": grant.record.lawful_basis,
        "notice": grant.record.notice_key,
        "notice_version": grant.record.notice_version,
    }
    db.commit()
    consent_service.publish_scope_changed(db, profile)
    source_ip, user_agent = _get_client_info(request)
    audit_logger.log(
        event_type=AuditEventType.PRIVACY_CONSENT_GRANT,
        outcome=AuditOutcome.SUCCESS,
        user_id=ctx.user.id,
        username=str(ctx.user.email),
        source_ip=source_ip,
        user_agent=user_agent,
        details=audit_details,
        organization_id=organization_id,
    )
    return out


@user_router.get("/consent/me", response_model=MyConsentSummaryOut)
def get_my_consent_summary(
    ctx: ProfileCtx,
    _grant: RequestContext = NoGrant,
    db: Session = Depends(get_db),
    cursor: CursorQuery = None,
    limit: LimitQuery = None,
) -> MyConsentSummaryOut:
    """Counts by consent state of the caller's own profiles and recordings, and a page of profiles."""
    return consent_admin.my_summary(
        db, int(ctx.user.id), ctx.org_id, after_id=_cursor(cursor), limit=limit
    )


@admin_consent_router.get("", response_model=ProfileConsentPage)
def list_consent_admin(
    admin: SuperAdmin,
    ctx: ProfileCtx,
    db: Session = Depends(get_db),
    state: ProfileConsentState | None = None,
    cursor: CursorQuery = None,
    limit: LimitQuery = None,
) -> ProfileConsentPage:
    """Profiles with their consent, newest first (super_admin).

    A single-tenant deployment lists every profile: that is instance administration. In a
    multi-tenant one a profile's name is its tenant's content, which platform staff reach only
    through a grant (#1281), so the list is the active tenant's: every profile when the
    request's bypass sees the whole scope, the caller's own otherwise. An organization's
    consent list is its administrators' (``GET /org-admin/privacy/consent``).
    """
    if ctx.bypass.mode is TenancyMode.SINGLE:
        return consent_admin.consent_page(
            db, organization_id=None, state=state, after_id=_cursor(cursor), limit=limit
        )
    return consent_admin.consent_page(
        db,
        organization_id=ctx.org_id,
        tenant_scoped=True,
        owner_user_id=None if ctx.bypass.sees_all_in_scope else int(admin.id),
        state=state,
        after_id=_cursor(cursor),
        limit=limit,
    )


@org_admin_consent_router.get("", response_model=ProfileConsentPage)
def list_consent_org_admin(
    ctx: RequestContext = Depends(require_org_admin),
    db: Session = Depends(get_db),
    state: ProfileConsentState | None = None,
    cursor: CursorQuery = None,
    limit: LimitQuery = None,
) -> ProfileConsentPage:
    """The caller's organization's profiles with their consent, newest first."""
    return consent_admin.consent_page(
        db, organization_id=org_id_of(ctx), state=state, after_id=_cursor(cursor), limit=limit
    )

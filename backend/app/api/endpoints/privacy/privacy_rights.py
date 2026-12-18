"""Exports and data subject requests (issues #1132, #796).

Three routers, mounted in ``api/router.py``:

* ``user_router`` (``/privacy``, any signed-in user, refused under a support grant): ask for an
  export of your own data, follow it and download it; record your own requests and withdraw them.
* ``admin_router`` (``/admin/privacy``, super_admin): export a person's data, and run the request
  log: list (with an overdue view), record one that arrived outside the app, move, extend, link.
* ``org_router`` (``/org-admin/privacy``, ``org.defaults``, organization admin): the same for the
  organization's members and the requests stamped with it.

An export or request that is not the caller's to see is a 404, never a 403. The archive is built
by a worker (``tasks/privacy_export_task.py``); these routes only queue it and hand out a
short-lived presigned link. Contract and error codes: ``app.schemas.privacy_rights``.
"""

from __future__ import annotations

from typing import NoReturn
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy.orm import Session

from app import models
from app.api.deps_context import RequestContext
from app.api.deps_context import get_current_context
from app.api.deps_context import refuse_under_support_grant
from app.api.deps_context import require_org_admin
from app.api.endpoints.auth import get_current_active_superuser
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.organizations.org_admin import org_id_of
from app.api.endpoints.privacy.privacy_rights_wire import dsr_outs
from app.api.endpoints.privacy.privacy_rights_wire import export_outs
from app.api.rate_limit import get_auth_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.db.base import get_db
from app.db.keyset import InvalidCursorError
from app.db.keyset import clamp_limit
from app.db.keyset import decode_id_cursor
from app.db.keyset import next_id_cursor
from app.models.privacy_export import PrivacyExport
from app.schemas.privacy_rights import AdminDsrCreate
from app.schemas.privacy_rights import AdminExportCreate
from app.schemas.privacy_rights import DsrCreate
from app.schemas.privacy_rights import DsrOut
from app.schemas.privacy_rights import DsrPage
from app.schemas.privacy_rights import DsrPatch
from app.schemas.privacy_rights import ExportCreate
from app.schemas.privacy_rights import ExportDownload
from app.schemas.privacy_rights import ExportOut
from app.schemas.privacy_rights import ExportPage
from app.schemas.privacy_rights import OrgExportCreate
from app.services.access.support_access_service import coded_error
from app.services.auth.reauth import can_reauthenticate
from app.services.auth.reauth import verify_reauth
from app.services.privacy import dsr_queries
from app.services.privacy import dsr_service
from app.services.privacy import export_collect_queries
from app.services.privacy import export_queries
from app.services.privacy import rights_audit
from app.services.privacy.dsr_service import DsrError
from app.services.privacy.export import service as export_service
from app.services.privacy.export.service import ExportError
from app.tasks.privacy.privacy_export_task import privacy_export_build_task

user_router = APIRouter(dependencies=[Depends(refuse_under_support_grant)])
admin_router = APIRouter()
org_router = APIRouter()

_NOT_FOUND = "Not found."


def _fail(error: ExportError | DsrError) -> NoReturn:
    raise coded_error(error.status, error.code, error.code.replace("_", " ").capitalize() + ".")


def _not_found() -> NoReturn:
    raise coded_error(status.HTTP_404_NOT_FOUND, "not_found", _NOT_FOUND)


def _after(cursor: str | None) -> int | None:
    try:
        return decode_id_cursor(cursor)
    except InvalidCursorError as error:
        raise coded_error(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_cursor", "Invalid cursor."
        ) from error


def _dispatch_build(db: Session, export: PrivacyExport) -> None:
    """Hand a committed export to the worker (the build task lives above the services layer).

    Raises:
        HTTPException: 503 ``queue_unavailable`` when the broker refused the job. The row is
            marked failed first, so it never sits ``pending`` with nothing coming for it.
    """
    try:
        privacy_export_build_task.delay(str(export.uuid))
    except Exception as exc:
        export_queries.mark_failed(db, int(export.id), "queue_unavailable")
        db.commit()
        raise coded_error(
            status.HTTP_503_SERVICE_UNAVAILABLE, "queue_unavailable", "Queue unavailable."
        ) from exc


def _export_response(
    db: Session,
    request: Request,
    export: PrivacyExport,
    created: bool,
    actor: models.User,
) -> ExportOut:
    """Commit, dispatch the build for a new job, audit, and answer for the route."""
    db.commit()
    if created:
        _dispatch_build(db, export)
    ip, agent = _get_client_info(request)
    rights_audit.export_requested(
        export, actor_id=int(actor.id), ip=ip, user_agent=agent, created=created
    )
    return export_outs(db, [export])[0]


# --- the person ------------------------------------------------------------------------------


@user_router.post("/me/exports", response_model=ExportOut, status_code=status.HTTP_202_ACCEPTED)
@limiter.limit(get_auth_rate_limit(), key_func=user_or_ip_key)
def request_my_export(
    request: Request,
    response: Response,  # required by slowapi
    body: ExportCreate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ExportOut:
    """Queue an archive of the caller's own data (account, or one of their speaker profiles).

    An export of the same scope that is already queued or running is returned instead of a new one.
    """
    try:
        export, created = export_service.request_for_person(
            db,
            subject=ctx.user,
            scope=body.scope,
            profile_uuid=body.profile_uuid,
            organization_id=None,
            requested_by_user_id=int(ctx.user.id),
            self_service=True,
        )
    except ExportError as error:
        _fail(error)
    return _export_response(db, request, export, created, ctx.user)


@user_router.get("/me/exports", response_model=ExportPage)
def list_my_exports(
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ExportPage:
    """The caller's exports, newest first (including ones an administrator requested for them)."""
    size = clamp_limit(limit)
    rows = export_queries.page_for_owner(db, int(ctx.user.id), _after(cursor), size)
    return ExportPage(
        items=export_outs(db, rows), next_cursor=next_id_cursor([int(r.id) for r in rows], size)
    )


@user_router.get("/me/exports/{export_uuid}", response_model=ExportOut)
def get_my_export(
    export_uuid: UUID,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ExportOut:
    """One of the caller's exports. Anyone else's is a 404."""
    export = export_queries.get_for_owner(db, export_uuid, int(ctx.user.id))
    if export is None:
        _not_found()
    return export_outs(db, [export])[0]


@user_router.post("/me/exports/{export_uuid}/download", response_model=ExportDownload)
def download_my_export(
    export_uuid: UUID,
    request: Request,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> ExportDownload:
    """A ten-minute presigned link to a ready archive. 409 ``export_not_ready`` until then."""
    export = export_queries.get_for_owner(db, export_uuid, int(ctx.user.id))
    if export is None:
        _not_found()
    try:
        link = export_service.download_link(export)
    except ExportError as error:
        _fail(error)
    ip, agent = _get_client_info(request)
    rights_audit.export_downloaded(export, actor_id=int(ctx.user.id), ip=ip, user_agent=agent)
    return ExportDownload(url=link.url, expires_at=export.expires_at or link.expires_at)


@user_router.post("/me/requests", response_model=DsrOut, status_code=status.HTTP_201_CREATED)
@limiter.limit(get_auth_rate_limit(), key_func=user_or_ip_key)
def create_my_request(
    request: Request,
    response: Response,  # required by slowapi
    body: DsrCreate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> DsrOut:
    """Record a request about the caller's own data and start its deadline.

    ``access`` and ``export`` also queue the archive while self-service export is on; ``erasure``
    schedules the existing self-service erasure when it is on and the caller re-authenticates in
    the body (``password`` or ``mfa_code``); every other kind waits for an administrator.
    """
    user = ctx.user
    reauthenticated = False
    if body.kind == "erasure" and (body.password or body.mfa_code):
        if not can_reauthenticate(db, user):
            raise coded_error(
                status.HTTP_409_CONFLICT,
                "reauth_unavailable",
                "This account cannot confirm a request here. Ask the operator of this deployment.",
            )
        password = body.password.get_secret_value() if body.password else None
        if not verify_reauth(db, user, password=password, mfa_code=body.mfa_code):
            raise coded_error(
                status.HTTP_403_FORBIDDEN,
                "reauth_required",
                "The password or code was not accepted.",
            )
        reauthenticated = True
    try:
        received = dsr_service.receive_self_service(
            db,
            user=user,
            organization_id=ctx.org_id,
            kind=body.kind,
            message=body.message,
            profile_uuid=body.profile_uuid,
            reauthenticated=reauthenticated,
        )
    except DsrError as error:
        _fail(error)
    db.commit()
    ip, agent = _get_client_info(request)
    rights_audit.dsr_received(received.request, actor_id=int(user.id), ip=ip, user_agent=agent)
    if received.export_to_dispatch is not None:
        _dispatch_build(db, received.export_to_dispatch)
        rights_audit.export_requested(
            received.export_to_dispatch,
            actor_id=int(user.id),
            ip=ip,
            user_agent=agent,
            created=True,
        )
    out = dsr_outs(db, [received.request])[0]
    if out.erasure_ledger_uuid is not None:
        rights_audit.self_erasure_requested(
            user_id=int(user.id), ledger_uuid=str(out.erasure_ledger_uuid), ip=ip, user_agent=agent
        )
    return out


@user_router.get("/me/requests", response_model=DsrPage)
def list_my_requests(
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> DsrPage:
    """The caller's own requests, newest first."""
    size = clamp_limit(limit)
    rows = dsr_queries.requests_for_subject_page(db, int(ctx.user.id), _after(cursor), size)
    return DsrPage(
        items=dsr_outs(db, rows), next_cursor=next_id_cursor([int(r.id) for r in rows], size)
    )


@user_router.post("/me/requests/{request_uuid}/cancel", response_model=DsrOut)
def cancel_my_request(
    request_uuid: UUID,
    request: Request,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(get_current_context),
) -> DsrOut:
    """Withdraw one of the caller's open requests. Anyone else's is a 404."""
    row = dsr_queries.get_request(db, request_uuid, subject_user_id=int(ctx.user.id))
    if row is None:
        _not_found()
    previous = row.status
    try:
        row = dsr_service.cancel_by_subject(db, row)
    except DsrError as error:
        _fail(error)
    db.commit()
    ip, agent = _get_client_info(request)
    rights_audit.dsr_status_change(
        row,
        previous_status=previous,
        actor_id=int(ctx.user.id),
        ip=ip,
        user_agent=agent,
        changes=["status"],
    )
    return dsr_outs(db, [row])[0]


# --- the request log, for an administrator ---------------------------------------------------


def _list_requests(
    db: Session,
    organization_id: int | None,
    status_filter: str | None,
    kind: str | None,
    overdue: bool,
    cursor: str | None,
    limit: int,
) -> DsrPage:
    size = clamp_limit(limit)
    after = _after(cursor)
    if overdue:
        rows = dsr_queries.overdue_page(
            db,
            now=dsr_service.now(),
            organization_id=organization_id,
            after_id=after,
            limit=size,
        )
    else:
        rows = dsr_queries.requests_page(
            db,
            organization_id=organization_id,
            status=status_filter,
            kind=kind,
            after_id=after,
            limit=size,
        )
    return DsrPage(
        items=dsr_outs(db, rows), next_cursor=next_id_cursor([int(r.id) for r in rows], size)
    )


def _record_request(
    db: Session,
    request: Request,
    body: AdminDsrCreate,
    actor: models.User,
    organization_id: int | None,
) -> DsrOut:
    subject = None
    if body.subject_user_uuid is not None:
        subject = (
            export_collect_queries.member_by_uuid(db, body.subject_user_uuid, organization_id)
            if organization_id is not None
            else export_collect_queries.user_by_uuid(db, body.subject_user_uuid)
        )
        if subject is None:
            _not_found()
    try:
        row = dsr_service.create(
            db,
            kind=body.kind,
            channel="admin_recorded",
            organization_id=organization_id,
            subject_user=subject,
            subject_reference=(body.subject_reference or "").strip() or None,
            requested_by_user_id=int(actor.id),
            message=body.message,
            received_at=body.received_at,
        )
    except DsrError as error:
        _fail(error)
    db.commit()
    ip, agent = _get_client_info(request)
    rights_audit.dsr_received(row, actor_id=int(actor.id), ip=ip, user_agent=agent)
    return dsr_outs(db, [row])[0]


def _read_request(db: Session, request_uuid: UUID, organization_id: int | None) -> DsrOut:
    row = dsr_queries.get_request(db, request_uuid, organization_id=organization_id)
    if row is None:
        _not_found()
    return dsr_outs(db, [row])[0]


def _patch_request(
    db: Session,
    request: Request,
    request_uuid: UUID,
    body: DsrPatch,
    actor: models.User,
    organization_id: int | None,
) -> DsrOut:
    row = dsr_queries.get_request(db, request_uuid, organization_id=organization_id)
    if row is None:
        _not_found()
    previous = row.status
    try:
        row, changes = dsr_service.apply_update(
            db,
            row,
            handler_id=int(actor.id),
            status=body.status,
            outcome=body.outcome,
            response_note=body.response_note,
            extended_due_at=body.extended_due_at,
            extension_reason=body.extension_reason,
            export_uuid=body.export_uuid,
            erasure_ledger_uuid=body.erasure_ledger_uuid,
            consent_record_uuid=body.consent_record_uuid,
        )
    except DsrError as error:
        _fail(error)
    db.commit()
    ip, agent = _get_client_info(request)
    rights_audit.dsr_status_change(
        row,
        previous_status=previous,
        actor_id=int(actor.id),
        ip=ip,
        user_agent=agent,
        changes=changes,
    )
    return dsr_outs(db, [row])[0]


def _export_for(
    db: Session,
    request: Request,
    *,
    subject: models.User | None,
    scope: str,
    profile_uuid: UUID | None,
    organization_id: int | None,
    dsr_uuid: UUID | None,
    actor: models.User,
    request_org_id: int | None,
) -> ExportOut:
    """An administrator's export of ``subject``'s data, optionally linked to a request."""
    if subject is None:
        _not_found()
    try:
        row = None
        if dsr_uuid is not None:
            row = dsr_queries.get_request(db, dsr_uuid, organization_id=request_org_id)
            if row is None:
                _not_found()
            # Decided before the export exists: a refused link must not leave an export behind.
            dsr_service.assert_exportable_for(
                db, row, owner_id=int(subject.id), organization_id=organization_id
            )
        export, created = export_service.request_for_person(
            db,
            subject=subject,
            scope=scope,
            profile_uuid=profile_uuid,
            organization_id=organization_id,
            requested_by_user_id=int(actor.id),
            self_service=False,
        )
        if row is not None:
            dsr_service.link(db, row, export_uuid=export.uuid)
    except (ExportError, DsrError) as error:
        _fail(error)
    return _export_response(db, request, export, created, actor)


@admin_router.post("/exports", response_model=ExportOut, status_code=status.HTTP_202_ACCEPTED)
def admin_export(
    request: Request,
    body: AdminExportCreate,
    db: Session = Depends(get_db),
    actor: models.User = Depends(get_current_active_superuser),
) -> ExportOut:
    """Export a person's data (super_admin), optionally linking it to one of their requests."""
    return _export_for(
        db,
        request,
        subject=export_collect_queries.user_by_uuid(db, body.user_uuid),
        scope=body.scope,
        profile_uuid=body.profile_uuid,
        organization_id=None,
        dsr_uuid=body.dsr_uuid,
        actor=actor,
        request_org_id=None,
    )


@admin_router.get("/requests", response_model=DsrPage)
def admin_list_requests(
    status_filter: str | None = Query(None, alias="status"),
    kind: str | None = Query(None),
    overdue: bool = Query(False, description="Open requests past their deadline only"),
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    _actor: models.User = Depends(get_current_active_superuser),
) -> DsrPage:
    """Every request, newest first; ``overdue=true`` is the overdue view."""
    return _list_requests(db, None, status_filter, kind, overdue, cursor, limit)


@admin_router.post("/requests", response_model=DsrOut, status_code=status.HTTP_201_CREATED)
def admin_record_request(
    request: Request,
    body: AdminDsrCreate,
    db: Session = Depends(get_db),
    actor: models.User = Depends(get_current_active_superuser),
) -> DsrOut:
    """Record a request that arrived outside the app; its deadline runs from ``received_at``."""
    return _record_request(db, request, body, actor, None)


@admin_router.get("/requests/{request_uuid}", response_model=DsrOut)
def admin_get_request(
    request_uuid: UUID,
    db: Session = Depends(get_db),
    _actor: models.User = Depends(get_current_active_superuser),
) -> DsrOut:
    """One request with its links."""
    return _read_request(db, request_uuid, None)


@admin_router.patch("/requests/{request_uuid}", response_model=DsrOut)
def admin_patch_request(
    request: Request,
    request_uuid: UUID,
    body: DsrPatch,
    db: Session = Depends(get_db),
    actor: models.User = Depends(get_current_active_superuser),
) -> DsrOut:
    """Extend, link, start, complete or reject a request."""
    return _patch_request(db, request, request_uuid, body, actor, None)


# --- the same, for an organization administrator ---------------------------------------------


@org_router.post("/exports", response_model=ExportOut, status_code=status.HTTP_202_ACCEPTED)
def org_export(
    request: Request,
    body: OrgExportCreate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> ExportOut:
    """Export a member's rows stamped with the caller's organization (nothing else of theirs)."""
    org_id = org_id_of(ctx)
    return _export_for(
        db,
        request,
        subject=export_collect_queries.member_by_uuid(db, body.user_uuid, org_id),
        scope="org_member",
        profile_uuid=None,
        organization_id=org_id,
        dsr_uuid=body.dsr_uuid,
        actor=ctx.user,
        request_org_id=org_id,
    )


@org_router.get("/requests", response_model=DsrPage)
def org_list_requests(
    status_filter: str | None = Query(None, alias="status"),
    kind: str | None = Query(None),
    overdue: bool = Query(False),
    cursor: str | None = Query(None),
    limit: int = Query(50, ge=1, le=100),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> DsrPage:
    """The organization's requests, newest first; ``overdue=true`` is the overdue view."""
    return _list_requests(db, org_id_of(ctx), status_filter, kind, overdue, cursor, limit)


@org_router.post("/requests", response_model=DsrOut, status_code=status.HTTP_201_CREATED)
def org_record_request(
    request: Request,
    body: AdminDsrCreate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> DsrOut:
    """Record a request for a member of the organization (or a named non-member subject)."""
    return _record_request(db, request, body, ctx.user, org_id_of(ctx))


@org_router.get("/requests/{request_uuid}", response_model=DsrOut)
def org_get_request(
    request_uuid: UUID,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> DsrOut:
    """One of the organization's requests. Another organization's is a 404."""
    return _read_request(db, request_uuid, org_id_of(ctx))


@org_router.patch("/requests/{request_uuid}", response_model=DsrOut)
def org_patch_request(
    request: Request,
    request_uuid: UUID,
    body: DsrPatch,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> DsrOut:
    """Extend, link, start, complete or reject one of the organization's requests."""
    return _patch_request(db, request, request_uuid, body, ctx.user, org_id_of(ctx))

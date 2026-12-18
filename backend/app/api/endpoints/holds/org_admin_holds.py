"""``/org-admin/holds``: an organization's legal holds (issue #1276).

An organization administrator places a hold on named files or on a whole collection, lists
them, and releases them. A hold keeps its files from deletion, retention, account or GDPR
erasure and reprocessing (``services/hold_guard`` is what every destroy path asks); this router
only changes the facts that answer reads (``services/content_hold_service``).

Isolation: every lookup carries ``organization_id == ctx.org_id`` IN THE QUERY. A file or
collection of another organization, a personal one and a missing one are the same 404, and so
is a hold of another organization, so the routes are not an existence oracle. The organization
comes from the resolved request context, never from the path, query or body.

Gating: ``require_org_admin`` plus the server-enforced ``org.legal_hold`` capability (mounted in
``api/router.py`` with no platform-admin bypass and refused under a support grant). Platform
staff are not organization administrators, so they cannot place or release an organization's
hold through the product. The reason is read by this organization's administrators only.

``GET /org-admin/holds/files/search`` is the "Place a hold" picker: a title or file-name search
over every file of the organization (every member's, the trash, hidden and taken-down files
included), which is exactly what ``POST`` here accepts. The gallery list could not serve it: it
shows an administrator their own and shared files only.
"""

import logging
from collections.abc import Iterable
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Query
from fastapi import Request
from fastapi import Response
from fastapi import status
from sqlalchemy.orm import Session

from app.api.deps_context import require_org_admin
from app.api.endpoints.organizations.org_admin import org_id_of
from app.api.rate_limit import get_search_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import user_or_ip_key
from app.core.constants.holds import ORG_HOLD_RATE_LIMIT
from app.db.base import get_db
from app.models.content_hold import ContentHold
from app.schemas.content_hold import AdminFileSearchResult
from app.schemas.content_hold import HoldCreate
from app.schemas.content_hold import HoldList
from app.schemas.content_hold import HoldOut
from app.schemas.content_hold import HoldRelease
from app.services.access.request_context import RequestContext
from app.services.audit.org_audit_queries import member_labels
from app.services.files.admin_file_search import ADMIN_FILE_SEARCH_MAX
from app.services.files.admin_file_search import admin_file_search_result
from app.services.files.admin_file_search import search_files_for_admin
from app.services.holds import content_hold_service as holds
from app.services.holds.content_hold_queries import find_org_hold
from app.services.holds.content_hold_queries import list_holds
from app.services.holds.content_hold_queries import org_files_by_uuid
from app.services.holds.content_hold_records import hold_records
from app.services.holds.content_hold_records import people_of
from app.services.media_collections.collection_visibility import visible_collections_by_uuid

logger = logging.getLogger(__name__)

router = APIRouter()

_ERROR_STATUS = {
    "reason_length": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "no_files": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "too_many_files": status.HTTP_422_UNPROCESSABLE_CONTENT,
    "already_released": status.HTTP_409_CONFLICT,
    # Not-in-your-organization and not-found are one answer by design.
    "not_org_file": status.HTTP_404_NOT_FOUND,
    "not_org_collection": status.HTTP_404_NOT_FOUND,
    "not_found": status.HTTP_404_NOT_FOUND,
}


def _http(error: holds.HoldRequestError) -> HTTPException:
    return HTTPException(
        status_code=_ERROR_STATUS.get(error.code, status.HTTP_400_BAD_REQUEST),
        detail=error.message,
    )


def _find_hold(db: Session, org_id: int, hold_uuid: UUID) -> ContentHold:
    hold = find_org_hold(db, org_id, hold_uuid)
    if hold is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Hold not found")
    return hold


def _serialize(
    db: Session, org_id: int, rows: Iterable[ContentHold], *, with_files: bool = False
) -> list[HoldOut]:
    rows = list(rows)
    return hold_records(db, rows, member_labels(db, org_id, people_of(rows)), with_files=with_files)


@router.get("", response_model=HoldList)
def list_org_holds(
    active_only: bool = Query(True, description="Only holds that are still in force"),
    limit: int = Query(100, ge=1, le=200),
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> Any:
    """This organization's holds, newest first."""
    org_id = org_id_of(ctx)
    rows, next_cursor = list_holds(db, org_id, active_only=active_only, limit=limit, cursor=cursor)
    return HoldList(holds=_serialize(db, org_id, rows), limit=limit, next_cursor=next_cursor)


@router.get("/files/search", response_model=AdminFileSearchResult)
@limiter.limit(get_search_rate_limit(), key_func=user_or_ip_key)
def search_org_hold_files(
    request: Request,
    response: Response,
    q: str = Query(..., min_length=1, max_length=200, description="Part of a title or file name"),
    limit: int = Query(20, ge=1, le=ADMIN_FILE_SEARCH_MAX),
    cursor: str | None = Query(None, description="Opaque cursor from the previous next_cursor"),
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> Any:
    """This organization's files whose title or file name contains ``q``, for the hold picker."""
    matches, next_cursor = search_files_for_admin(
        db, search=q.strip(), organization_id=org_id_of(ctx), limit=limit, cursor=cursor
    )
    return admin_file_search_result(matches, next_cursor, limit=limit, with_organization=False)


@router.get("/{hold_uuid}", response_model=HoldOut)
def get_org_hold(
    hold_uuid: UUID,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> Any:
    """One hold of this organization, with the files it covers (up to 500)."""
    org_id = org_id_of(ctx)
    return _serialize(db, org_id, [_find_hold(db, org_id, hold_uuid)], with_files=True)[0]


@router.post("", response_model=HoldOut, status_code=status.HTTP_201_CREATED)
@limiter.shared_limit(ORG_HOLD_RATE_LIMIT, scope="org_hold", key_func=user_or_ip_key)
def place_org_hold(
    request: Request,
    response: Response,
    body: HoldCreate,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> Any:
    """Place a hold on named files, or on a whole collection (its files now and later)."""
    org_id = org_id_of(ctx)
    try:
        if body.scope == "file":
            wanted = {str(u) for u in body.file_uuids}
            files = org_files_by_uuid(db, org_id, wanted)
            if len(files) != len(wanted):
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
            change = holds.place_file_hold(
                db,
                org_id=org_id,
                actor=ctx.user,
                files=files,
                reason=body.reason,
                matter_ref=body.matter_ref,
            )
        else:
            found = visible_collections_by_uuid(
                db, int(ctx.user.id), org_id, [str(body.collection_uuid)]
            )
            if not found:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND, detail="Collection not found"
                )
            change = holds.place_collection_hold(
                db,
                org_id=org_id,
                actor=ctx.user,
                collection=found[0],
                reason=body.reason,
                matter_ref=body.matter_ref,
            )
    except holds.HoldRequestError as error:
        # Every refusal is raised before the service writes anything, so nothing to undo.
        raise _http(error) from None
    holds.record_hold_change(db, request, ctx.user, change)
    db.commit()
    holds.finish_hold_change(db, request, ctx.user, change)
    return _serialize(db, org_id, [change.hold])[0]


@router.post("/{hold_uuid}/release", response_model=HoldOut)
@limiter.shared_limit(ORG_HOLD_RATE_LIMIT, scope="org_hold", key_func=user_or_ip_key)
def release_org_hold(
    request: Request,
    response: Response,
    hold_uuid: UUID,
    body: HoldRelease,
    db: Session = Depends(get_db),
    ctx: RequestContext = Depends(require_org_admin),
) -> Any:
    """Release a hold. Files another hold or the platform still covers stay held."""
    org_id = org_id_of(ctx)
    hold = _find_hold(db, org_id, hold_uuid)
    try:
        change = holds.release_hold(
            db, org_id=org_id, actor=ctx.user, hold=hold, reason=body.reason
        )
    except holds.HoldRequestError as error:
        # Every refusal is raised before the service writes anything, so nothing to undo.
        raise _http(error) from None
    holds.record_hold_change(db, request, ctx.user, change)
    db.commit()
    holds.finish_hold_change(db, request, ctx.user, change)
    return _serialize(db, org_id, [change.hold])[0]

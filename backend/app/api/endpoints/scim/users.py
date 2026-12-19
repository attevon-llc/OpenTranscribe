"""``/scim/v2/Users`` — RFC 7644 §3.2–§3.6.

Transport only: parse, page, render. Every write goes through
``services/scim_service.py``, which is where the rules live (no ``super_admin``, no
role writes, deactivation revokes sessions, delete means disable).
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from fastapi import status
from fastapi.responses import JSONResponse
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.endpoints.scim.auth import require_scim_token
from app.api.endpoints.scim.errors import SCIMError
from app.api.endpoints.scim.errors import SCIMJSONResponse
from app.api.endpoints.scim.errors import bad_request
from app.api.endpoints.scim.errors import conflict
from app.api.endpoints.scim.errors import not_found
from app.api.endpoints.scim.filters import parse_eq_filter
from app.api.endpoints.scim.filters import parse_pagination
from app.api.endpoints.scim.patch_ops import build_user_update
from app.auth.service_accounts import is_service_account
from app.db.base import get_db
from app.models.scim_token import SCIMToken
from app.models.user import User
from app.schemas.scim import SCIMPatchRequest
from app.schemas.scim import SCIMUserRequest
from app.schemas.scim import list_response
from app.schemas.scim import user_resource
from app.schemas.scim_responses import SCIMUserList
from app.schemas.scim_responses import SCIMUserResource
from app.services.accounts.user_queries import get_user_by_uuid
from app.services.scim import scim_service
from app.services.scim.scim_queries import get_groups_of_user
from app.services.scim.scim_queries import list_users_page
from app.utils.identity_email import normalize_identity_email
from app.utils.uuid_parse import parse_uuid_or_none

router = APIRouter()
logger = logging.getLogger(__name__)

#: The attributes ``GET /Users?filter=`` accepts. See ``filters.py`` for why the
#: supported grammar is one production rather than a partial implementation.
USER_FILTER_ATTRS = ("userName", "externalId")


def _scim_json(body: dict[str, Any], status_code: int = status.HTTP_200_OK) -> JSONResponse:
    """Render a SCIM body with the media type RFC 7644 §3.1 requires."""
    return SCIMJSONResponse(status_code=status_code, content=body)


def _group_refs(db: Session, user: User) -> list[dict[str, str]]:
    """The user's group memberships, as SCIM resource references."""
    rows = get_groups_of_user(db, user.id)
    return [{"value": str(g.uuid), "display": str(g.name)} for g in rows]


def _load_user(db: Session, user_id: str) -> User:
    """Resolve a SCIM ``id`` (our account UUID) or raise 404."""
    user = get_user_by_uuid(db, user_id) if _is_uuid(user_id) else None
    # A service account (issue #1393) is invisible to SCIM: GET, PATCH and DELETE are 404.
    if user is None or is_service_account(user):
        raise not_found("User", user_id)
    return user


def _is_uuid(value: str) -> bool:
    """Whether *value* parses as a UUID.

    A malformed id must be a clean 404, not a ``DataError`` wrapped in a 500 — an IdP
    retries a 404 and escalates a 500.
    """
    return parse_uuid_or_none(value) is not None


def _translate(exc: Exception) -> SCIMError:
    """Map a service-layer refusal onto its SCIM error."""
    if isinstance(exc, scim_service.SCIMConflictError):
        return conflict(str(exc))
    return SCIMError(status.HTTP_403_FORBIDDEN, str(exc), scim_type="mutability")


@router.get("/Users", response_model=SCIMUserList, response_class=SCIMJSONResponse)
def list_users(
    request: Request,
    startIndex: int = Query(1),  # noqa: N803 - SCIM wire name
    count: int | None = Query(None),
    filter: str | None = Query(None),  # noqa: A002 - SCIM wire name
    db: Session = Depends(get_db),
    _token: SCIMToken = Depends(require_scim_token),
) -> JSONResponse:
    """List or search users. Supports ``userName eq`` / ``externalId eq``."""
    del request
    offset, limit = parse_pagination(startIndex, count)
    email: str | None = None
    external_id: str | None = None

    parsed = parse_eq_filter(filter, allowed=USER_FILTER_ATTRS)
    if parsed:
        attribute, value = parsed
        if attribute == "userName":
            email = normalize_identity_email(value)
        else:
            external_id = value

    rows, total = list_users_page(
        db, email=email, external_id=external_id, offset=offset, limit=limit
    )
    return _scim_json(
        list_response(
            [user_resource(u, groups=_group_refs(db, u)) for u in rows],
            total=total,
            start_index=offset + 1,
        )
    )


@router.get("/Users/{user_id}", response_model=SCIMUserResource, response_class=SCIMJSONResponse)
def get_user(
    user_id: str,
    db: Session = Depends(get_db),
    _token: SCIMToken = Depends(require_scim_token),
) -> JSONResponse:
    """Fetch one user by SCIM id."""
    user = _load_user(db, user_id)
    return _scim_json(user_resource(user, groups=_group_refs(db, user)))


@router.post(
    "/Users",
    status_code=status.HTTP_201_CREATED,
    response_model=SCIMUserResource,
    response_class=SCIMJSONResponse,
)
def create_user(
    payload: SCIMUserRequest,
    db: Session = Depends(get_db),
    token: SCIMToken = Depends(require_scim_token),
) -> JSONResponse:
    """Provision a new account.

    An address that already exists is a **409**, never a silent update: RFC 7644
    §3.3 requires it, and every IdP treats the 409 as "already provisioned, switch to
    PATCH" rather than as a failure.
    """
    email = payload.resolved_email()
    if not email:
        raise bad_request("userName must be an email address, or emails must contain one")

    try:
        user = scim_service.create_user(
            db,
            email=email,
            display_name=payload.resolved_display_name(),
            external_id=payload.externalId,
            active=True if payload.active is None else bool(payload.active),
            actor=str(token.name),
        )
    except (scim_service.SCIMConflictError, scim_service.SCIMForbiddenError) as exc:
        raise _translate(exc) from exc
    return _scim_json(user_resource(user, groups=[]), status.HTTP_201_CREATED)


@router.put("/Users/{user_id}", response_model=SCIMUserResource, response_class=SCIMJSONResponse)
def replace_user(
    user_id: str,
    payload: SCIMUserRequest,
    db: Session = Depends(get_db),
    token: SCIMToken = Depends(require_scim_token),
) -> JSONResponse:
    """Replace a user's mutable attributes — a genuine RFC 7644 §3.5.1 full replace.

    ``userName`` is required, matching ``POST /Users``: it is the account's SCIM
    identifier and there is no default it could fall back to. Every other
    attribute the request omits is cleared/defaulted rather than left as the
    resource's current value — see ``scim_service.update_user``'s ``full_replace``
    docstring for the exact default each field gets.
    """
    user = _load_user(db, user_id)
    email = payload.resolved_email()
    if not email:
        raise bad_request("userName must be an email address, or emails must contain one")
    try:
        updated = scim_service.update_user(
            db,
            user,
            email=email,
            display_name=payload.resolved_display_name(),
            external_id=payload.externalId,
            active=payload.active,
            actor=str(token.name),
            full_replace=True,
        )
    except (scim_service.SCIMConflictError, scim_service.SCIMForbiddenError) as exc:
        raise _translate(exc) from exc
    return _scim_json(user_resource(updated, groups=_group_refs(db, updated)))


@router.patch("/Users/{user_id}", response_model=SCIMUserResource, response_class=SCIMJSONResponse)
def patch_user(
    user_id: str,
    payload: SCIMPatchRequest,
    db: Session = Depends(get_db),
    token: SCIMToken = Depends(require_scim_token),
) -> JSONResponse:
    """Apply a ``PatchOp``.

    The supported operation set is closed and documented in
    ``api/endpoints/scim/patch_ops.py``; anything outside it is a 400
    ``invalidPath`` rather than a 200 that changed nothing.
    """
    user = _load_user(db, user_id)
    if not payload.Operations:
        raise bad_request("A PatchOp must carry at least one operation")

    updates = build_user_update(payload.Operations)
    # `user` has one name column, so the two name parts collapse into it. Doing that
    # here rather than in patch_ops keeps the parser free of schema knowledge.
    given = updates.pop("given_name", None)
    family = updates.pop("family_name", None)
    if given is not None or family is not None:
        current = str(user.full_name or "")
        current_given, _, current_family = current.partition(" ")
        merged = " ".join(
            p for p in (given or current_given, family or current_family) if p
        ).strip()
        if merged:
            updates.setdefault("display_name", merged)

    try:
        updated = scim_service.update_user(db, user, actor=str(token.name), **updates)
    except (scim_service.SCIMConflictError, scim_service.SCIMForbiddenError) as exc:
        raise _translate(exc) from exc
    return _scim_json(user_resource(updated, groups=_group_refs(db, updated)))


@router.delete("/Users/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_user(
    user_id: str,
    db: Session = Depends(get_db),
    token: SCIMToken = Depends(require_scim_token),
) -> Response:
    """**Soft-disable** the account and revoke its sessions.

    Not a row deletion. Open WebUI's equivalent is documented as "deactivate" and
    performs a cascading hard delete that destroys the user's content; a connector
    dropping someone from its assignment scope must not be able to erase their
    transcripts. Real erasure is ``gdpr_erasure_service``, behind an explicit
    administrator action.
    """
    user = _load_user(db, user_id)
    try:
        scim_service.update_user(db, user, active=False, actor=str(token.name))
    except (scim_service.SCIMConflictError, scim_service.SCIMForbiddenError) as exc:
        raise _translate(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)

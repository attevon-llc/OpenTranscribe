"""Service accounts and their tokens — ``/api/admin/service-accounts`` (issue #1393).

**super_admin tier**, the same tier and capability as SCIM tokens: an integration credential is
infrastructure (``backend/app/auth/CLAUDE.md``, privilege tiers). Handlers are thin: parse, call
one service function, audit, serialize. The plaintext token appears only in the create and
rotate answers; lists never carry it or its digest.

There is no delete or deactivate route here: the Users page already does both
(``DELETE /admin/users/{uuid}``, ``PUT /users/{uuid}`` ``is_active``), and deleting the account
cascades its tokens.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import Query
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints.auth.dependencies import get_current_active_superuser
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.db.base import get_db
from app.models.service_token import ServiceToken
from app.models.user import User
from app.schemas.service_token import ServiceAccountCreate
from app.schemas.service_token import ServiceAccountPage
from app.schemas.service_token import ServiceAccountResponse
from app.schemas.service_token import ServiceTokenCreate
from app.schemas.service_token import ServiceTokenCreatedResponse
from app.schemas.service_token import ServiceTokenPage
from app.schemas.service_token import ServiceTokenResponse
from app.schemas.service_token import ServiceTokenRotate
from app.services.access.uuid_helpers import validate_uuids
from app.services.accounts import service_token_service

router = APIRouter()

_PAGE_DEFAULT = 50
_PAGE_MAX = 200


def _uuid(value: str) -> UUID:
    """Parse a path or cursor UUID like every other admin path (400 when malformed)."""
    return validate_uuids([value])[0]


def _cursor(value: str | None) -> UUID | None:
    return None if value is None else _uuid(value)


def _token_response(token: ServiceToken, successor: UUID | None = None) -> ServiceTokenResponse:
    return ServiceTokenResponse(
        uuid=token.uuid,
        name=token.name,
        scopes=list(token.scopes),
        created_at=token.created_at,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        revoked_at=token.revoked_at,
        rate_limit_per_minute=token.rate_limit_per_minute,
        max_concurrent_jobs=token.max_concurrent_jobs,
        display_status=service_token_service.display_status(token),
        replaced_by_uuid=successor,
    )


def _token_details(token: ServiceToken) -> dict[str, Any]:
    expires_at: datetime = token.expires_at
    return {
        "token_uuid": str(token.uuid),
        "name": token.name,
        "scopes": list(token.scopes),
        "expires_at": expires_at.isoformat(),
        "rate_limit_per_minute": token.rate_limit_per_minute,
        "max_concurrent_jobs": token.max_concurrent_jobs,
    }


def _audit(
    request: Request,
    event: AuditEventType,
    admin: User,
    account: User,
    details: dict[str, Any],
) -> None:
    client_ip, user_agent = _get_client_info(request)
    audit_logger.log(
        event_type=event,
        outcome=AuditOutcome.SUCCESS,
        user_id=admin.id,
        username=str(admin.email),
        source_ip=client_ip,
        user_agent=user_agent,
        target_user_id=account.id,
        target_username=str(account.full_name or account.email),
        details=details,
    )


@router.get("", response_model=ServiceAccountPage)
def list_service_accounts(
    cursor: str | None = Query(None, description="The last uuid of the previous page"),
    limit: int = Query(_PAGE_DEFAULT, ge=1, le=_PAGE_MAX),
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_active_superuser),
) -> ServiceAccountPage:
    """A keyset page of service accounts, newest first, with their token roll-up."""
    listing = service_token_service.list_service_accounts(
        db, before_uuid=_cursor(cursor), limit=limit
    )
    items = []
    for row in listing.rows:
        summary = listing.summaries.get(row.id)
        items.append(
            ServiceAccountResponse(
                uuid=row.uuid,
                name=row.full_name or "",
                is_active=row.is_active,
                created_at=row.created_at,
                active_token_count=summary.active_count if summary else 0,
                last_used_at=summary.last_used_at if summary else None,
            )
        )
    next_cursor = listing.rows[-1].uuid if len(listing.rows) == limit else None
    return ServiceAccountPage(items=items, next_cursor=next_cursor)


@router.post("", response_model=ServiceAccountResponse, status_code=status.HTTP_201_CREATED)
def create_service_account(
    request: Request,
    body: ServiceAccountCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_active_superuser),
) -> ServiceAccountResponse:
    """Create a non-person integration account (it cannot sign in; it holds tokens)."""
    account = service_token_service.create_service_account(db, name=body.name, actor=admin)
    _audit(
        request,
        AuditEventType.SERVICE_ACCOUNT_CREATE,
        admin,
        account,
        {"account_uuid": str(account.uuid), "name": body.name},
    )
    return ServiceAccountResponse(
        uuid=account.uuid,
        name=account.full_name or "",
        is_active=account.is_active,
        created_at=account.created_at,
    )


@router.get("/{account_uuid}/tokens", response_model=ServiceTokenPage)
def list_service_tokens(
    account_uuid: str,
    cursor: str | None = Query(None, description="The last uuid of the previous page"),
    limit: int = Query(_PAGE_DEFAULT, ge=1, le=_PAGE_MAX),
    db: Session = Depends(get_db),
    _admin: User = Depends(get_current_active_superuser),
) -> ServiceTokenPage:
    """A keyset page of one account's tokens, newest first. Never carries a secret."""
    account = service_token_service.require_service_account(db, _uuid(account_uuid))
    tokens, successors = service_token_service.list_tokens(
        db, account, before_uuid=_cursor(cursor), limit=limit
    )
    items = [
        _token_response(t, successors.get(t.replaced_by_id) if t.replaced_by_id else None)
        for t in tokens
    ]
    next_cursor = tokens[-1].uuid if len(tokens) == limit else None
    return ServiceTokenPage(items=items, next_cursor=next_cursor)


@router.post(
    "/{account_uuid}/tokens",
    response_model=ServiceTokenCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_service_token(
    request: Request,
    account_uuid: str,
    body: ServiceTokenCreate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_active_superuser),
) -> ServiceTokenCreatedResponse:
    """Issue a token. The plaintext is in this answer and nowhere else, ever."""
    account = service_token_service.require_service_account(db, _uuid(account_uuid))
    token, raw = service_token_service.issue_token(
        db,
        account=account,
        name=body.name,
        scopes=list(body.scopes),
        expires_in_days=body.expires_in_days,
        rate_limit_per_minute=body.rate_limit_per_minute,
        max_concurrent_jobs=body.max_concurrent_jobs,
        actor=admin,
    )
    _audit(request, AuditEventType.SERVICE_TOKEN_CREATE, admin, account, _token_details(token))
    return ServiceTokenCreatedResponse(**_token_response(token).model_dump(), token=raw)


@router.post(
    "/{account_uuid}/tokens/{token_uuid}/rotate",
    response_model=ServiceTokenCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def rotate_service_token(
    request: Request,
    account_uuid: str,
    token_uuid: str,
    body: ServiceTokenRotate,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_active_superuser),
) -> ServiceTokenCreatedResponse:
    """Replace a token; the old one stops at once (grace 0) or when the grace ends."""
    account = service_token_service.require_service_account(db, _uuid(account_uuid))
    old, new, raw = service_token_service.rotate_token(
        db,
        account=account,
        token_uuid=_uuid(token_uuid),
        grace_period_hours=body.grace_period_hours,
        expires_in_days=body.expires_in_days,
        actor=admin,
    )
    details = _token_details(new) | {
        "replaced_token_uuid": str(old.uuid),
        "grace_period_hours": body.grace_period_hours,
    }
    _audit(request, AuditEventType.SERVICE_TOKEN_ROTATE, admin, account, details)
    return ServiceTokenCreatedResponse(**_token_response(new).model_dump(), token=raw)


@router.delete("/{account_uuid}/tokens/{token_uuid}", response_model=ServiceTokenResponse)
def revoke_service_token(
    request: Request,
    account_uuid: str,
    token_uuid: str,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_active_superuser),
) -> ServiceTokenResponse:
    """Revoke a token; effective on its very next request. Idempotent (SCIM precedent)."""
    account = service_token_service.require_service_account(db, _uuid(account_uuid))
    token = service_token_service.revoke_token(
        db, account=account, token_uuid=_uuid(token_uuid), actor=admin
    )
    _audit(request, AuditEventType.SERVICE_TOKEN_REVOKE, admin, account, _token_details(token))
    return _token_response(token)

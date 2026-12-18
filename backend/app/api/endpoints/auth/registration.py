"""User registration, password policy, and password reset endpoints."""

import logging
from datetime import UTC
from typing import Any
from typing import NoReturn

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from pydantic import BaseModel as PydanticBaseModel
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.auth.local_auth_gate import is_break_glass_account
from app.api.endpoints.auth.local_auth_gate import local_auth_enabled
from app.api.rate_limit import get_auth_rate_limit
from app.api.rate_limit import limiter
from app.auth.approval import initial_approval_status
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.identity_email_queries import find_user_by_identity_email
from app.auth.password_history import add_password_to_history
from app.auth.user_create import UserCreate
from app.core.auth_settings import get_auth_settings
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.core.role_names import ROLE_USER
from app.core.security import get_password_hash
from app.db.base import get_db
from app.models.user import User
from app.schemas.user import User as UserSchema

router = APIRouter()


logger = logging.getLogger(__name__)

_RESET_REQUEST_MESSAGE = "If that email address is registered, you will receive a reset link."
#: Must stay identical to what ``confirm_password_reset`` returns for a bad token.
_RESET_REJECTED_DETAIL = "Invalid or expired reset token"


# Pydantic request bodies for password reset endpoints
class PasswordResetRequestBody(PydanticBaseModel):
    """Request body that asks for a password-reset email."""

    email: str = ""


class PasswordResetConfirmBody(PydanticBaseModel):
    """Request body that completes a password reset with the emailed token."""

    token: str = ""
    new_password: str = ""


def _refuse_registered_email() -> NoReturn:
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail="Email already registered",
    )


@router.post("/register", response_model=UserSchema)
@limiter.limit(get_auth_rate_limit())
def register(
    request: Request, response: Response, user_in: UserCreate, db: Session = Depends(get_db)
) -> Any:
    """Register a new user.

    Password must meet the configured password policy requirements (FedRAMP IA-5):
    - Minimum length (default: 12 characters)
    - At least one uppercase letter
    - At least one lowercase letter
    - At least one digit
    - At least one special character
    - Cannot contain email username or name parts

    Self-registration only ever creates local-password accounts with the ``user``
    role; directory (LDAP) accounts are provisioned on their first directory login.

    Rate-limited like every other auth route — this was the ONLY one without a limiter,
    while creating accounts that are immediately active and GPU-capable (issue #284
    A0.11).

    Registration can be closed entirely, which a deployment fronted by an external
    IdP should always do. The switch is DB-backed (Settings -> Authentication ->
    Local) with ``ALLOW_OPEN_REGISTRATION`` as the env fallback, matching the
    precedence every other auth setting uses. It previously read the env var ONLY,
    so the admin-UI toggle that appeared to control this did nothing at all — a
    deployment running LDAP reported that users could still self-register (#354).
    """
    # local_enabled as well: the admin UI refuses allow_registration without it,
    # but the env fallbacks (ALLOW_OPEN_REGISTRATION / LOCAL_AUTH_ENABLED) are not
    # cross-validated, and an account minted here could never sign in (#997).
    auth_settings = get_auth_settings(db)
    if not auth_settings.allow_registration or not auth_settings.local_enabled:
        logger.warning(
            "Rejected registration attempt for %s: open registration is disabled",
            user_in.email,
        )
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Self-registration is disabled. Contact your administrator for an account.",
        )

    # Self-registration only ever creates a LOCAL account (auth_type is hardcoded
    # below). ``UserCreate.password`` became optional so an admin can provision an
    # external account without inventing one — refuse that shape here rather than
    # letting a passwordless body reach get_password_hash().
    if (user_in.auth_type or AUTH_TYPE_LOCAL) != AUTH_TYPE_LOCAL or not user_in.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Self-registration creates local password accounts only.",
        )

    # Check if email already exists. Not the guarantee: a concurrent registration of
    # the same address can pass this check too, and the unique index on user.email
    # refuses its insert below, which is answered exactly like this.
    user_exists = find_user_by_identity_email(db, user_in.email)

    if user_exists:
        _refuse_registered_email()

    # Note: Password validation is performed by the model_validator of UserCreate
    # (app.auth.user_create), which calls password_policy.validate_password()

    # Hash the password
    from datetime import datetime

    password_hash = get_password_hash(user_in.password)

    # A self-registered account is always local and never privileged.
    approval_status = initial_approval_status(db)
    db_user = User(
        email=user_in.email,
        full_name=user_in.full_name,
        hashed_password=password_hash,
        role=ROLE_USER,
        auth_type=AUTH_TYPE_LOCAL,
        is_active=True,
        is_superuser=False,
        password_changed_at=datetime.now(UTC),  # Track initial password time
        # Held for an administrator when require_account_approval is on. The
        # account is still CREATED — registration must not become an
        # account-existence oracle by behaving differently — it simply cannot be
        # used until somebody admits it.
        approval_status=approval_status,
    )

    db.add(db_user)
    try:
        db.commit()
    except IntegrityError:
        # get_db closes the session after the response, which rolls the failed
        # transaction back; nothing else runs on it here.
        _refuse_registered_email()
    db.refresh(db_user)

    # Product metric: local self-registration (API process). External/JIT
    # signups are counted in app.auth.external_sync.
    from app.core.metrics import user_signups_total

    user_signups_total.labels(method=AUTH_TYPE_LOCAL).inc()

    # Store initial password in history (FedRAMP IA-5)
    add_password_to_history(db, db_user.id, password_hash)
    db.commit()

    # Log user registration
    client_ip, user_agent = _get_client_info(request)
    audit_logger.log_admin_action(
        event_type=AuditEventType.ADMIN_USER_CREATE,
        admin_user_id=db_user.id,  # Self-registration
        admin_username=str(db_user.email),
        source_ip=client_ip,
        user_agent=user_agent,
        details={
            "registration_type": "self",
            "auth_type": AUTH_TYPE_LOCAL,
            "approval_status": approval_status,
        },
    )

    logger.info("Registered local account %s with role %s", db_user.email, db_user.role)
    return db_user


@router.get("/password-policy")
def get_password_policy() -> dict[str, Any]:
    """Get the current password policy requirements.

    Returns the configured password policy settings so the frontend can
    display requirements to users during registration and password changes.

    This endpoint is public (no authentication required) to allow displaying
    requirements on registration forms.
    """
    from app.auth.password_policy import get_policy_requirements

    return get_policy_requirements()


@router.post("/password-reset/request")
@limiter.limit(get_auth_rate_limit())
def request_password_reset_endpoint(
    request: Request,
    response: Response,
    body: "PasswordResetRequestBody",
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Request a password reset link.

    Always returns 200 regardless of whether the email exists to prevent
    email enumeration attacks. Rate limited per IP.

    With local authentication disabled only the break-glass account can be
    reset; every other request gets the same answer with no reset work and no
    audit write (issue #997) — see ``local_auth_gate`` for why this route is not
    simply 404 like the other local-account routes.
    """
    from app.services.auth.password_reset import request_password_reset

    if not local_auth_enabled(db):
        account = find_user_by_identity_email(db, body.email)
        if not is_break_glass_account(account):
            return {"message": _RESET_REQUEST_MESSAGE}

    # `_get_client_info` resolves through the trusted-proxy chain
    # (`app/utils/client_ip.py`) — the raw `request.client.host` this used to read
    # directly is the immediate peer, which behind a reverse proxy is the proxy's
    # own address, not the requester's (#910).
    client_ip, _ = _get_client_info(request)
    request_password_reset(db, body.email, client_ip)

    return {"message": _RESET_REQUEST_MESSAGE}


@router.post("/password-reset/confirm")
@limiter.limit(get_auth_rate_limit())
def confirm_password_reset_endpoint(
    request: Request,
    response: Response,
    body: "PasswordResetConfirmBody",
    db: Session = Depends(get_db),
) -> dict[str, str]:
    """Confirm a password reset with token and new password.

    Validates the token and sets the new password. Returns 400 if the
    token is invalid or expired. Rate limited per IP.

    With local authentication disabled only a break-glass account's token is
    redeemable; any other token gets the invalid-token answer without an audit
    write (issue #997).
    """
    from app.services.auth.password_reset import confirm_password_reset
    from app.services.auth.password_reset import reset_token_owner

    if not local_auth_enabled(db) and not is_break_glass_account(reset_token_owner(db, body.token)):
        raise HTTPException(status_code=400, detail=_RESET_REJECTED_DETAIL)

    # `confirm_password_reset` threads `ip_address` to every audit call it makes,
    # but this was the only production caller and never passed the fourth
    # argument — every completed/failed reset was audited with `source_ip=None`
    # (#910). Use `_get_client_info`, not `request.client.host`, for the same
    # trusted-proxy reason as the request handler above.
    client_ip, _ = _get_client_info(request)
    ok, errors = confirm_password_reset(db, body.token, body.new_password, client_ip)
    if not ok:
        detail = errors[0] if errors else _RESET_REJECTED_DETAIL
        raise HTTPException(status_code=400, detail=detail)

    return {"message": "Password has been reset successfully."}

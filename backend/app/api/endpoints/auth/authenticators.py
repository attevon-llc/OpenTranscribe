"""Per-auth-method credential verification used by the login flow.

One function per ``User.auth_type`` (local / LDAP / testing) plus the
shared user-record shaping helpers.
"""

import logging
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from fastapi import status
from pydantic import BaseModel
from pydantic import ConfigDict
from sqlalchemy.orm import Session

from app.api.overload_response import SIGN_IN_UNAVAILABLE_DETAIL
from app.api.overload_response import retry_after_headers
from app.auth.auth_settings import get_auth_settings
from app.auth.direct_auth import direct_authenticate_user
from app.auth.identity_email_queries import find_user_by_sign_in_name
from app.auth.ldap_auth import ldap_authenticate
from app.auth.ldap_directory import LdapDirectoryUnavailableError
from app.auth.local_login import authenticate_user
from app.core.auth_types import AUTH_TYPE_LDAP
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.core.auth_types import AUTH_TYPE_PKI
from app.core.exceptions import DirectoryUnavailableError
from app.core.exceptions import DomainError
from app.core.role_names import ROLE_SUPER_ADMIN
from app.core.security import burn_password_verification
from app.db.session_utils import end_read_transaction
from app.models.user import User
from app.services.accounts.user_queries import get_user_by_id
from app.services.accounts.user_queries import get_user_by_uuid
from app.services.auth.email_verification import assert_email_verified_for_local_login
from app.services.auth.idp_login_sync import sync_ldap_user_to_db

logger = logging.getLogger(__name__)


def _authenticate_testing_user(db: Session, username: str, password: str) -> str:
    """Authenticate user in testing environment.

    Args:
        db: Database session
        username: Username to authenticate
        password: Password to verify

    Returns:
        User UUID string

    Raises:
        HTTPException: If authentication fails
    """
    logger.info(f"Testing environment detected, using ORM auth for: {username}")
    user = authenticate_user(db, username, password)

    if not user:
        logger.warning(f"Failed login attempt for user: {username}")
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if not user.is_active:
        logger.warning(f"Login attempt for inactive user: {username}")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user account",
        )

    return str(user.uuid)  # Return UUID string for token


def _authenticate_ldap_user(db: Session, username: str, password: str) -> tuple[str, dict]:
    """Verify a login against the directory and return the account it maps to.

    Args:
        db: Request session.
        username: The typed login name.
        password: The typed password.

    Returns:
        ``(user uuid, token user data)`` for the provisioned or refreshed account.

    Raises:
        HTTPException: 401 when LDAP is disabled or the directory refuses the login,
            400 when the matching account is inactive.
        DirectoryUnavailableError: 503 with ``Retry-After`` when the directory cannot answer
            (unreachable, a server error, unusable directory settings). That is not a
            credential outcome, so it is never the uniform 401 and is not counted as a
            failed attempt.
    """
    # Resolved here, not at import, so the stored setting is read on every login.
    from app.auth.auth_settings import get_auth_settings

    bearer = {"WWW-Authenticate": "Bearer"}
    if not get_auth_settings(db).ldap_enabled:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="LDAP authentication is not enabled",
            headers=bearer,
        )

    try:
        ldap_user = ldap_authenticate(username, password, db=db)
    except LdapDirectoryUnavailableError as exc:
        logger.error("Directory login for %s unavailable: %s", username, exc)
        raise DirectoryUnavailableError(
            SIGN_IN_UNAVAILABLE_DETAIL, headers=retry_after_headers()
        ) from exc
    if not ldap_user:
        logger.warning("Directory login refused for %s", username)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect username or password",
            headers=bearer,
        )

    logger.info("Directory login accepted for %s", username)
    user = sync_ldap_user_to_db(db, ldap_user)
    if not user.is_active:
        logger.warning("Directory login for %s refused: the account is inactive", username)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Inactive user account")
    return str(user.uuid), _TokenUserData.of(user)


class _TokenUserData(BaseModel):
    """The user fields a login hands to token creation; field names are the dict keys."""

    model_config = ConfigDict(frozen=True)

    uuid: str
    email: str
    full_name: str | None
    role: str
    is_active: bool
    is_superuser: bool

    @classmethod
    def of(cls, user: User) -> dict[str, Any]:
        """The fields of ``user`` as the plain dict the login flow passes around."""
        return cls(
            uuid=str(user.uuid),
            email=user.email,
            full_name=user.full_name,
            role=user.role,
            is_active=user.is_active,
            is_superuser=user.is_superuser,
        ).model_dump()


def _ensure_user_uuid(db: Session, user_data: dict) -> str:
    """Ensure user_data has UUID, looking up from DB if needed.

    Args:
        db: Database session
        user_data: User data dict (may have 'uuid' or 'id')

    Returns:
        User UUID string

    Raises:
        HTTPException: If user not found
    """
    if "uuid" in user_data:
        return str(user_data["uuid"])

    # Direct auth returned integer ID, look up UUID
    user = get_user_by_id(db, user_data["id"])
    if not user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User not found",
        )
    user_data["uuid"] = str(user.uuid)
    return str(user.uuid)


def _check_user_active(user_data: dict, username: str) -> None:
    """Check if user is active, raise exception if not.

    Args:
        user_data: User data dict with 'is_active' field
        username: Username for logging

    Raises:
        HTTPException: If user is inactive
    """
    if not user_data.get("is_active", True):
        logger.warning("Refusing login for deactivated local account %s", username)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user account",
        )


def _authenticate_local_user(db: Session, username: str, password: str) -> tuple[str, dict] | None:
    """Authenticate local user via direct auth or ORM.

    Args:
        db: Database session
        username: Username to authenticate
        password: Password to verify

    Both branches end in ``assert_email_verified_for_local_login``: when the
    deployment sets ``require_email_verification``, an unverified address does
    not get a session. This is the only consumer of that setting — it was a
    declared auth-config key with no reader anywhere before v377. It is applied
    here, on the local-password path, so LDAP/OIDC/PKI logins (whose address is
    asserted by the provider) are untouched.

    Returns:
        Tuple of (uuid_str, user_data) if successful, None otherwise

    Raises:
        HTTPException: If user is inactive or their email is unverified
    """
    # The password hash is the slowest step of a login; no pooled connection waits on it.
    # Everything this request read so far is a read, so commit-and-release loses nothing.
    end_read_transaction(db)

    # Try direct auth first
    user_data = direct_authenticate_user(username, password)
    if user_data:
        logger.info("Local password accepted for %s (direct SQL path)", username)
        user_uuid_str = _ensure_user_uuid(db, user_data)
        _check_user_active(user_data, username)
        assert_email_verified_for_local_login(db, user_uuid_str)
        return user_uuid_str, user_data

    # Fall back to ORM-based auth
    logger.info("Falling back to the ORM password check for local user: %s", username)
    user = authenticate_user(
        db, username, password, before_hash=lambda found: end_read_transaction(db, found)
    )
    if not user:
        return None

    if not user.is_active:
        logger.warning("Refusing login for deactivated local account %s", username)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user account",
        )

    assert_email_verified_for_local_login(db, str(user.uuid))

    return str(user.uuid), _TokenUserData.of(user)


def _local_auth_permitted(db: Session, user: User | None) -> bool:
    """Whether *user* may authenticate with a local password on this deployment.

    Two deployment-level switches, both DB-backed (admin UI > .env > default):

    * ``local_enabled`` — may accounts holding a local password authenticate at all.
    * ``pki_allow_password_fallback`` — a **ceiling over the per-user**
      ``User.allow_local_fallback`` for PKI accounts: effective permission is
      ``per-user AND this``. The per-user flag stays the precise control; this is
      how a deployment turns password fallback off for every PKI account at once
      without editing them individually. Before this, the key was stored, typed,
      and read by nothing.

    An active ``super_admin`` is always permitted regardless of either — see the
    call site for why that break-glass exemption has to exist. It applies to the
    PKI ceiling for the same reason it applies to ``local_enabled``: auth
    configuration is super_admin-gated, so the account that could undo a
    misconfiguration must not be locked out by it.

    Args:
        db: Database session, used to resolve the DB-backed settings.
        user: The resolved account, or None when the identifier matched nobody.

    Returns:
        True when a local password may be accepted for this account.
    """
    if user is not None and user.is_active and user.role == ROLE_SUPER_ADMIN:
        return True

    auth_settings = get_auth_settings(db)

    if (
        user is not None
        and str(user.auth_type or "") == AUTH_TYPE_PKI
        and not auth_settings.pki_allow_password_fallback
    ):
        return False

    return bool(auth_settings.local_enabled)


#: Password hashes a refused local login costs: the raw-SQL check, then the ORM fallback
#: (``_authenticate_local_user`` runs both when the first answers "no").
_LOCAL_MISS_HASH_COUNT = 2


def _directory_outage(
    account: User | None, *, local_checked: bool, cause: DirectoryUnavailableError
) -> DirectoryUnavailableError:
    """The one answer to a login the directory could not settle.

    The answer must not depend on whether a local account exists (OWASP Authentication
    Cheat Sheet, "Authentication and Error Messages"; ASVS V2.2): a 401 for a local account
    next to a 503 for an unknown name would let a caller enumerate accounts during an
    outage. So every unsettled login is the same 503. What differs stays server-side:
    ``local_password_refused`` makes the login endpoint count the guess toward that
    account's lockout (an outage must not open a free guessing window), and a login that
    ran no local hash pays for one anyway so the response time is comparable.

    Args:
        account: The stored account the name resolved to, or ``None``.
        local_checked: A local password check ran and refused. It only hashes (and only
            counts) for an account that can hold a local password.
        cause: The outage as the directory layer raised it.
    """
    holds_local_password = account is not None and (
        account.auth_type == AUTH_TYPE_LOCAL or bool(account.allow_local_fallback)
    )
    if local_checked and holds_local_password:
        return DirectoryUnavailableError(
            SIGN_IN_UNAVAILABLE_DETAIL,
            headers=retry_after_headers(),
            local_password_refused=True,
        )
    for _ in range(_LOCAL_MISS_HASH_COUNT):
        burn_password_verification()
    return cause


def _authenticate_production_user(
    db: Session, username: str, password: str
) -> tuple[str, dict, str]:
    """Authenticate a production login against the local password and/or the directory.

    An account that may use a local password is tried locally first, then the directory.
    Any other account (or no account yet) is tried against the directory first; a stored
    account that the directory refuses gets one local attempt under its stored email.

    Returns:
        ``(user uuid, token user data, method)`` with method ``"local"`` or ``"ldap"``.

    Raises:
        HTTPException: the uniform 401 when every applicable source refuses.
        DirectoryUnavailableError: the directory could not answer and no local password
            settled the login. Unknown names, directory accounts and local accounts all get
            this same error (see ``_directory_outage``).
    """
    account = find_user_by_sign_in_name(db, username)
    local_first = (
        account is not None
        and (account.auth_type == AUTH_TYPE_LOCAL or account.allow_local_fallback)
        and _local_auth_permitted(db, account)
    )

    if account is not None and local_first:
        local_result = _authenticate_local_user(db, username, password)
        if local_result:
            return local_result[0], local_result[1], AUTH_TYPE_LOCAL
        logger.info("Local password check missed for %s; trying the directory", username)
        try:
            user_uuid, user_data = _authenticate_ldap_user(db, username, password)
        except DirectoryUnavailableError as outage:
            raise _directory_outage(account, local_checked=True, cause=outage) from None
        return user_uuid, user_data, AUTH_TYPE_LDAP

    try:
        user_uuid, user_data = _authenticate_ldap_user(db, username, password)
        return user_uuid, user_data, AUTH_TYPE_LDAP
    except (HTTPException, DomainError) as refusal:
        if account is None:
            if isinstance(refusal, DirectoryUnavailableError):
                raise _directory_outage(None, local_checked=False, cause=refusal) from None
            raise
        logger.info("Directory refused %s; trying the stored account's local password", username)
        fallback = _authenticate_local_user(db, str(account.email), password)
        if not fallback:
            if isinstance(refusal, DirectoryUnavailableError):
                raise _directory_outage(account, local_checked=True, cause=refusal) from None
            raise _credentials_refused() from None
        return fallback[0], fallback[1], AUTH_TYPE_LOCAL


def _credentials_refused() -> HTTPException:
    """The uniform 401 every credential refusal answers with."""
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Incorrect username or password",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _get_user_role(db: Session, user_uuid_str: str, user_data: dict | None = None) -> str:
    """Get user role for token generation.

    Args:
        db: Database session
        user_uuid_str: User UUID string
        user_data: Optional user data from direct auth

    Returns:
        User role string
    """
    if user_data and "role" in user_data:
        return str(user_data["role"])

    # Get role from database if not available in direct auth
    user_uuid = UUID(user_uuid_str)
    user_db = get_user_by_uuid(db, user_uuid)
    return str(user_db.role) if user_db else ""

"""The ``/token`` + ``/login`` endpoint and its authentication orchestration."""

import logging
from typing import NoReturn
from uuid import UUID

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import Response
from fastapi import status
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlalchemy.orm import Session

from app.api.endpoints.auth.authenticators import _authenticate_production_user
from app.api.endpoints.auth.authenticators import _authenticate_testing_user
from app.api.endpoints.auth.authenticators import _get_user_role
from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.auth.login_completion import _apply_password_expiry
from app.api.endpoints.auth.login_completion import _check_mfa_requirement
from app.api.endpoints.auth.login_completion import _generate_login_tokens
from app.api.overload_response import SIGN_IN_UNAVAILABLE_DETAIL
from app.api.overload_response import retry_after_headers
from app.api.rate_limit import get_auth_rate_limit
from app.api.rate_limit import get_login_ip_rate_limit
from app.api.rate_limit import limiter
from app.api.rate_limit import login_rate_key
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.auth.auth_settings import DynamicAuthSettings
from app.auth.auth_settings import get_auth_settings
from app.auth.identity_email_queries import find_user_by_sign_in_name
from app.auth.lockout import canonical_identifier
from app.auth.lockout import check_and_record_attempt
from app.auth.lockout_admin import get_lockout_info
from app.auth.refresh_token_queries import lock_active_sessions
from app.auth.session_ceiling import enforce_session_ceiling
from app.auth.session_ceiling import lock_user_for_session_mint
from app.core.auth_types import AUTH_TYPE_LDAP
from app.core.auth_types import AUTH_TYPE_LOCAL
from app.core.config import settings
from app.core.constants.auth import SESSION_CAP_EVICTION_BATCH_LIMIT
from app.core.db_overload import database_unreachable
from app.core.db_overload import reraise_db_overload
from app.core.env import testing_mode
from app.core.exceptions import DirectoryUnavailableError
from app.core.exceptions import DomainError
from app.core.role_names import ROLE_SUPER_ADMIN
from app.db.base import get_db
from app.models.user import User
from app.schemas.user import Token
from app.services.accounts.user_queries import get_user_by_uuid

router = APIRouter()


logger = logging.getLogger(__name__)


class AccountLookupError(Exception):
    """The login attempt's account lookup raised, so its lockout bucket is unknown."""


#: The values ``schemas/auth_config.py`` admits for ``concurrent_session_policy``.
CONCURRENT_SESSION_POLICIES = frozenset({"reject", "terminate_oldest"})


def _perform_authentication(
    db: Session, username: str, password: str
) -> tuple[bool, str, dict, str]:
    """Handle testing vs production authentication.

    Args:
        db: Database session
        username: Username to authenticate
        password: Password to verify

    Returns:
        Tuple of (auth_success, user_uuid_str, user_data, actual_auth_method)
        - auth_success: True if authentication succeeded
        - user_uuid_str: User UUID string (empty if failed)
        - user_data: User data dict (empty if failed or testing)
        - actual_auth_method: How the user actually authenticated ("local", "ldap", etc.)
          Empty when authentication failed.

    Raises:
        HTTPException: Only for genuinely unexpected errors. Bad credentials AND a
            disabled account both come back as a plain failure.
    """
    # TESTING enables auth shortcuts (a fabricated user, a password-free login path).
    # Gate on is_hardened as well, so the flag can never take effect in a real
    # deployment even if it leaks into the environment (issue #284 A0.8).
    testing_environment = testing_mode() and not settings.is_hardened

    try:
        if testing_environment:
            user_uuid_str = _authenticate_testing_user(db, username, password)
            return True, user_uuid_str, {}, AUTH_TYPE_LOCAL

        user_uuid_str, user_data, actual_auth_method = _authenticate_production_user(
            db, username, password
        )
        return True, user_uuid_str, user_data, actual_auth_method
    except (HTTPException, DomainError) as auth_error:
        if auth_error.status_code == status.HTTP_401_UNAUTHORIZED:
            return False, "", {}, ""
        if auth_error.status_code == status.HTTP_400_BAD_REQUEST:
            # "Inactive user account". Surfacing that 400 to an anonymous caller was a
            # username-enumeration oracle (every other failure is a uniform 401), and
            # because it was raised before the lockout recorder ran it also let an
            # attacker probe a disabled account without ever tripping lockout. Treat it
            # as an ordinary failed attempt; the reason stays in the server log only.
            logger.warning("Login refused for username=%s: %s", username, auth_error.detail)
            return False, "", {}, ""
        # Re-raise genuinely unexpected errors.
        raise


def _resolve_lockout_account(db: Session, username: str, user_uuid_str: str) -> User | None:
    """Resolve the account this login attempt targets, or ``None``.

    Called **once per attempt, unconditionally**, and its result feeds both the
    lockout-exemption decision and the lockout bucket key. Doing it once matters for
    more than tidiness: the query is the only account-existence probe on the login
    path, so running it on exactly one code path for hits and misses alike keeps the
    server's timing profile independent of whether the account exists.

    Args:
        db: Database session
        username: Submitted username (email or LDAP uid)
        user_uuid_str: UUID of the authenticated user, empty when the attempt failed

    Returns:
        The matching ``User`` row, or ``None`` when nothing matched.

    Raises:
        AccountLookupError: The query itself failed. Kept distinct from "no match":
            reading it as a miss keyed the lockout bucket on the submitted alias.
    """
    try:
        if user_uuid_str:
            return get_user_by_uuid(db, UUID(user_uuid_str))
        return find_user_by_sign_in_name(db, username)
    except Exception as exc:
        # An overload is the request's 503, like one anywhere else on this path; only a
        # failure of this query itself is the fail-secure refusal below.
        reraise_db_overload(exc)
        logger.warning("Could not resolve the account for a login attempt", exc_info=True)
        raise AccountLookupError from exc


def _refuse_unresolved_attempt(
    username: str,
    auth_success: bool,
    client_ip: str,
    user_agent: str,
    auth_settings: DynamicAuthSettings,
    auth_method: str,
) -> NoReturn:
    """Refuse a login attempt whose account could not be resolved (fail secure).

    Without the account neither its lockout bucket nor its exemption is known, so no
    such attempt may succeed; the answer is one 503 whatever the password, and a
    login cannot complete without the database in any case (a session is a row).
    A failed attempt is still counted on the normalised submitted identifier (the
    account's own bucket whenever its email was typed) and audited. A correct one is
    audited only: counting it would lock out a user who retries through an outage,
    and recording it as a success would clear a counter for an unknown account.

    Raises:
        HTTPException: 503, identical for both outcomes.
    """
    if auth_success:
        audit_logger.log_login_failure(
            username=username,
            source_ip=client_ip,
            user_agent=user_agent,
            error_code="ACCOUNT_LOOKUP_FAILED",
            auth_method=auth_method or "unknown",
        )
    else:
        _handle_lockout_check(
            username,
            canonical_identifier(username, None),
            False,
            client_ip,
            user_agent,
            auth_settings,
            auth_method=auth_method,
        )
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail=SIGN_IN_UNAVAILABLE_DETAIL,
        headers=retry_after_headers(),
    )


def _count_refused_local_password(
    username: str,
    lockout_identifier: str,
    client_ip: str,
    user_agent: str,
    auth_settings: DynamicAuthSettings,
    exempt_from_lockout: bool,
) -> None:
    """Count a refused local password toward its account's lockout during a directory outage.

    The response is a 503 either way (see ``authenticators._directory_outage``), so the
    count is the only place the guess shows: without it an outage is a free guessing
    window against every local account. An account already locked answers the same 503.
    The caller passes the bucket and exemption from the attempt's one account lookup, so
    this never queries for the account itself.

    A failure here is logged and swallowed: the caller answers 503 whatever happens, and
    a store that cannot answer cannot sign anyone in either.
    """
    try:
        _handle_lockout_check(
            username,
            lockout_identifier,
            False,
            client_ip,
            user_agent,
            auth_settings,
            exempt_from_lockout=exempt_from_lockout,
            auth_method=AUTH_TYPE_LOCAL,
        )
    except Exception:
        logger.warning("Could not count a refused local password during an outage", exc_info=True)


def _answer_outage(
    outage: DirectoryUnavailableError,
    username: str,
    lockout_identifier: str,
    client_ip: str,
    user_agent: str,
    auth_settings: DynamicAuthSettings,
    exempt_from_lockout: bool,
) -> NoReturn:
    """Answer a login the directory could not settle: the outage's one 503.

    An outage itself is never counted toward lockout (the user retries through it); only
    a local password that was checked and refused is. The answer is the same whether it
    was counted, the account is locked, or the name is unknown.

    Raises:
        DirectoryUnavailableError: always, the outage as the directory layer raised it.
    """
    if outage.local_password_refused:
        _count_refused_local_password(
            username,
            lockout_identifier,
            client_ip,
            user_agent,
            auth_settings,
            exempt_from_lockout,
        )
    raise outage


def _is_exempt_from_lockout(user: User | None) -> bool:
    """Whether this login attempt targets a lockout-exempt account.

    The account is resolved from the attempt itself (see ``_resolve_lockout_account``),
    so the exemption applies to failures as well as successes (NIST AC-7 allows
    exempting emergency-access accounts, and a super admin that can be locked out by an
    attacker is the outage that exemption exists to prevent). Attempts are still
    recorded for audit — see ``lockout._record_attempt_audit_only``.

    Args:
        user: The resolved account, or None when the identifier matched nothing.

    Returns:
        bool: True only for a ``super_admin`` that has local fallback enabled.
    """
    if not user or not getattr(user, "allow_local_fallback", False):
        return False
    return bool(user.role == ROLE_SUPER_ADMIN)


def _handle_lockout_check(
    username: str,
    lockout_identifier: str,
    auth_success: bool,
    client_ip: str,
    user_agent: str,
    auth_settings: DynamicAuthSettings,
    exempt_from_lockout: bool = False,
    auth_method: str = "",
) -> tuple[bool, int | None]:
    """Handle lockout logic with atomic check-and-record.

    Args:
        username: Username as submitted. Used only for the audit record — the audit
            trail should show what the caller actually typed.
        lockout_identifier: Canonical lockout bucket for the account this attempt
            targets (``lockout.canonical_identifier``). Every alias of one account
            shares this key, so the threshold counts attempts per account rather than
            per spelling.
        auth_success: Whether authentication succeeded
        client_ip: Client IP address
        user_agent: Client user agent
        auth_settings: The request's resolved auth config (DB > .env > default). The
            audit record must state the policy that was **actually enforced**; reading
            ``settings.ACCOUNT_LOCKOUT_*`` from .env here made the audit artefact
            report one threshold while lockout applied another, and a compliance
            record that misstates the control in force is worse than one that omits it.
        exempt_from_lockout: If True, record attempts for audit but never lock.
            Used for super admin accounts with allow_local_fallback.
        auth_method: How the caller actually authenticated. Empty on a failure where no
            method ever succeeded, which is audited as "unknown".

    Returns:
        Tuple of (is_locked, unlock_time)
        - is_locked: True if account is locked
        - unlock_time: Time when account unlocks (or None)

    Note:
        Also logs audit events for lockout and login failures.
    """
    # Atomic lockout check and record (prevents race conditions - CRITICAL-1 fix)
    lockout_result = check_and_record_attempt(
        lockout_identifier, success=auth_success, exempt_from_lockout=exempt_from_lockout
    )
    is_locked, unlock_datetime = lockout_result
    unlock_time: int | None = int(unlock_datetime.timestamp()) if unlock_datetime else None

    if is_locked:
        # Check if account was just locked (lockout event) vs already locked
        lockout_info = get_lockout_info(lockout_identifier)
        if lockout_info["failed_attempts"] >= auth_settings.account_lockout_threshold:
            # Account was just locked - log lockout event
            audit_logger.log_account_lockout(
                username=username,
                source_ip=client_ip,
                user_agent=user_agent,
                lockout_duration_minutes=auth_settings.account_lockout_duration_minutes,
                failed_attempts=lockout_info["failed_attempts"],
            )
        return True, unlock_time

    if not auth_success:
        # Authentication failed but not locked (yet)
        lockout_info = get_lockout_info(lockout_identifier)
        audit_logger.log_login_failure(
            username=username,
            source_ip=client_ip,
            user_agent=user_agent,
            error_code="INVALID_CREDENTIALS",
            # The method that was actually used, not "whatever LDAP_ENABLED implies":
            # deriving it from the setting audited EVERY failure on an LDAP-enabled
            # deployment as an LDAP failure, including local-password failures.
            auth_method=auth_method or "unknown",
            lockout_count=lockout_info.get("lockout_count", 0),
        )

    return False, None


def _enforce_concurrent_session_limit(
    db: Session,
    user_db: User,
    max_concurrent_sessions: int,
    concurrent_session_policy: str,
    client_ip: str,
    user_agent: str,
) -> None:
    """Apply the AC-10 concurrent-session policy before a new session is issued.

    Args:
        db: Database session
        user_db: The authenticated user row
        max_concurrent_sessions: The enforced cap (the caller only calls when > 0)
        concurrent_session_policy: ``reject`` or ``terminate_oldest``; any other
            value is enforced as ``reject`` (and logged)
        client_ip: Client IP address, for the audit record
        user_agent: Client user agent, for the audit record

    Raises:
        HTTPException: 429 when the cap is reached under the ``reject`` policy.
    """
    # Lock the USER row first and hold it until the new session is minted (the
    # refresh-token insert commits it). Locking only the existing session rows below
    # could not serialise two sign-ins: neither sees the row the other is about to
    # insert, so both counted one slot free and both minted. With the user row held,
    # the second sign-in waits here, then counts the first one's session.
    lock_user_for_session_mint(db, user_db.id)

    # Row locks on the existing active sessions, so the eviction below works on a
    # stable set. Cannot use with_for_update() on an aggregate, so count the rows.
    active_session_rows = lock_active_sessions(db, user_db.id)
    active_sessions = len(active_session_rows)

    if active_sessions >= max_concurrent_sessions:
        if concurrent_session_policy not in CONCURRENT_SESSION_POLICIES:
            # The admin API validates this value; a row written another way or a
            # mistyped .env value does not pass through it. The stricter policy wins.
            logger.warning(
                "Unrecognised concurrent_session_policy %r; enforcing 'reject'",
                concurrent_session_policy,
            )
            concurrent_session_policy = "reject"
        if concurrent_session_policy == "reject":
            # AC-10 refusal is an event in its own right; it was previously
            # invisible to the audit log, so a user repeatedly blocked at the
            # session cap left no trace a reviewer could find.
            audit_logger.log(
                event_type=AuditEventType.AUTH_SESSION_LIMIT_EXCEEDED,
                user_id=user_db.id,
                username=str(user_db.email),
                outcome=AuditOutcome.FAILURE,
                source_ip=client_ip,
                user_agent=user_agent,
                error_code="CONCURRENT_SESSION_LIMIT",
                details={
                    "policy": "reject",
                    "max_concurrent_sessions": max_concurrent_sessions,
                    "active_sessions": active_sessions,
                },
            )
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=(
                    f"Maximum {max_concurrent_sessions} concurrent sessions reached. "
                    "Please logout from another device."
                ),
            )
        if concurrent_session_policy == "terminate_oldest" and active_session_rows:
            # Delegate the actual eviction to the shared ceiling enforcer
            # (issue #632) rather than revoking a single Python-computed
            # `min()` row: "evict exactly one, mint exactly one" is a
            # conservation law once active_sessions is already >= the cap, so
            # it can never bring the count DOWN, only hold it steady — and
            # with no gap lock, two concurrent logins can each see room for
            # one more and both mint, netting +1. `enforce_session_ceiling`
            # is a post-condition instead ("keep the newest N-1, so the
            # session about to be minted lands at exactly N"), which is what
            # actually converges regardless of arrival rate. The
            # `with_for_update()` lock above is kept: `reject` still needs a
            # stable count to refuse on.
            evicted_jtis = enforce_session_ceiling(
                db,
                user_db.id,
                max_concurrent_sessions - 1,
                batch_limit=SESSION_CAP_EVICTION_BATCH_LIMIT,
            )
            db.commit()

            # AUTH_SESSION_LIMIT_EXCEEDED, not AUTH_SESSION_EXPIRED: this
            # session did not time out, it was evicted to make room. The
            # purpose-built event existed with zero emitters, so searching the
            # audit log for AC-10 enforcement returned nothing while eviction
            # noise was indistinguishable from ordinary session expiry.
            audit_logger.log(
                event_type=AuditEventType.AUTH_SESSION_LIMIT_EXCEEDED,
                user_id=user_db.id,
                username=str(user_db.email),
                outcome=AuditOutcome.SUCCESS,
                source_ip=client_ip,
                user_agent=user_agent,
                error_code="CONCURRENT_SESSION_LIMIT",
                details={
                    "reason": "concurrent_session_limit",
                    "policy": "terminate_oldest",
                    "max_concurrent_sessions": max_concurrent_sessions,
                    "active_sessions": active_sessions,
                    "sessions_revoked": len(evicted_jtis),
                },
            )


def _login_form(
    request: Request, form_data: OAuth2PasswordRequestForm = Depends()
) -> OAuth2PasswordRequestForm:
    """The sign-in form, with its username recorded for the rate-limit key.

    Runs during dependency resolution, i.e. before the limited endpoint, which is when
    ``rate_limit.login_rate_key`` reads it.
    """
    request.state.login_username = canonical_identifier(form_data.username, None)
    return form_data


@router.post("/token", response_model=Token)
@router.post("/login", response_model=Token)  # Add alias for frontend compatibility
@limiter.limit(get_auth_rate_limit(), key_func=login_rate_key)
@limiter.limit(get_login_ip_rate_limit())
def login_for_access_token(
    request: Request,
    response: Response,
    form_data: OAuth2PasswordRequestForm = Depends(_login_form),
    db: Session = Depends(get_db),
) -> JSONResponse:
    """OAuth2 compatible token login, get an access token for future requests.

    Rate limited to prevent brute force attacks.
    Account lockout enforced after repeated failed attempts.

    Uses atomic check-and-record for lockout to prevent race conditions where
    multiple concurrent requests could bypass lockout by checking before
    the failed attempt is recorded.

    Args:
        request: FastAPI request object (for rate limiting)
        form_data: OAuth2 form data with username and password
        db: Database session
        response: The outgoing response, for headers and cookies.

    Returns:
        Access token and token type

    Raises:
        HTTPException: If authentication fails, account locked, or rate limit exceeded
    """
    username = form_data.username
    logger.info(f"Login attempt for user: {username}")
    outage: DirectoryUnavailableError | None = None

    try:
        # Perform authentication (handles testing vs production)
        try:
            auth_success, user_uuid_str, user_data, actual_auth_method = _perform_authentication(
                db, username, form_data.password
            )
        except DirectoryUnavailableError as unavailable:
            # The directory could not answer, so nothing is known about the credentials.
            # The attempt still runs the one account lookup below, so an outage costs the
            # same for a known and an unknown name; it ends in this same 503 either way.
            outage = unavailable
            auth_success, user_uuid_str, user_data, actual_auth_method = False, "", {}, ""

        # Get client info for audit logging
        client_ip, user_agent = _get_client_info(request)
        if outage is not None:
            audit_logger.log_login_failure(
                username=username,
                source_ip=client_ip,
                user_agent=user_agent,
                error_code="DIRECTORY_UNAVAILABLE",
                auth_method=AUTH_TYPE_LDAP,
            )

        # ONE resolution of the auth config for the whole request. Every policy value
        # this endpoint reports (lockout threshold/duration, password max age, session
        # limits) must be the one that was ENFORCED — these used to read `settings.*`
        # from .env while enforcement had moved to the DB-backed config, so the audit
        # record and the user-facing response both described a policy nobody applied.
        auth_settings = get_auth_settings(db)

        # ONE account lookup serves both the exemption decision and the lockout key.
        # Resolved BEFORE the attempt is recorded and regardless of the outcome:
        # computing the exemption only on success made it useless, since it is FAILED
        # attempts that lock an account — and check_and_record_attempt short-circuits
        # for exempt callers, so it never cleared the counter on success either.
        try:
            account = _resolve_lockout_account(db, username, user_uuid_str)
        except AccountLookupError:
            if outage is None:
                _refuse_unresolved_attempt(
                    username, auth_success, client_ip, user_agent, auth_settings, actual_auth_method
                )
            account = None
        exempt_from_lockout = _is_exempt_from_lockout(account)

        # Canonical bucket: every alias of one account (email, ldap_uid, case
        # variations) counts against a single threshold. Keying on the submitted
        # string gave a two-alias account two counters and doubled its effective
        # lockout threshold.
        lockout_identifier = canonical_identifier(
            username, str(account.email) if account is not None else None
        )

        if outage is not None:
            _answer_outage(
                outage,
                username,
                lockout_identifier,
                client_ip,
                user_agent,
                auth_settings,
                exempt_from_lockout,
            )

        # Handle lockout check and recording
        is_locked, _ = _handle_lockout_check(
            username,
            lockout_identifier,
            auth_success,
            client_ip,
            user_agent,
            auth_settings,
            exempt_from_lockout=exempt_from_lockout,
            auth_method=actual_auth_method,
        )

        if is_locked:
            # Return same error as invalid credentials to prevent username enumeration
            logger.warning(f"Login blocked for locked account: {username}")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        if not auth_success:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Incorrect username or password",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Get user from database
        user_uuid = UUID(user_uuid_str)
        user_db = get_user_by_uuid(db, user_uuid)
        if not user_db:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="User not found",
                headers={"WWW-Authenticate": "Bearer"},
            )

        # Get user's role for inclusion in the token
        user_role = _get_user_role(db, user_uuid_str, user_data)

        # Password expiry (FedRAMP IA-5(1)). Evaluated before the MFA branch so the
        # flag is set even when the caller still owes a second factor — it is the
        # dependency gate, not this response, that confines them afterwards.
        _apply_password_expiry(
            db, user_db, actual_auth_method, client_ip, user_agent, auth_settings
        )

        # FedRAMP AC-10: Enforce concurrent session limit.
        # DB-backed (admin UI) over .env, like the rest of the auth config — these
        # read `settings.*` directly, so the Session tab's limit and policy were
        # inert and only an .env edit plus a restart could change them. Reuses the
        # resolution taken at the top of the request rather than taking a second one.
        max_concurrent_sessions = auth_settings.max_concurrent_sessions
        concurrent_session_policy = auth_settings.concurrent_session_policy

        if max_concurrent_sessions > 0:
            _enforce_concurrent_session_limit(
                db,
                user_db,
                max_concurrent_sessions,
                concurrent_session_policy,
                client_ip,
                user_agent,
            )

        # Check if MFA is required for this user (FedRAMP IA-2)
        # Pass actual_auth_method so fallback logins still get MFA
        mfa_response = _check_mfa_requirement(
            db, user_db, user_uuid_str, user_role, actual_auth_method=actual_auth_method
        )
        if mfa_response:
            return mfa_response

        # Generate tokens and return response
        return _generate_login_tokens(
            request,
            db,
            user_db,
            user_uuid_str,
            user_role,
            user_agent,
            client_ip,
            auth_method=actual_auth_method,
        )

    except (HTTPException, DomainError):
        raise
    except Exception as e:
        if outage is not None:
            # Whatever failed while settling an outage, the answer stays the outage's 503.
            logger.warning("Login for %s: outage handling failed", username, exc_info=True)
            raise outage from e
        # The database could not answer, so nothing about the credentials is known: 503
        # with Retry-After, never 401 (a 401 sent the SPA into a sign-in retry storm under
        # load, #1337 M2) and never 500. No lockout attempt was recorded for it.
        reraise_db_overload(e)
        if database_unreachable(e):
            logger.warning("Login for %s: database unreachable (%s)", username, type(e).__name__)
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail=SIGN_IN_UNAVAILABLE_DETAIL,
                headers=retry_after_headers(),
            ) from e
        logger.error("Unexpected error during authentication: %s", e, exc_info=True)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="An unexpected error occurred during authentication",
            headers={"WWW-Authenticate": "Bearer"},
        ) from e

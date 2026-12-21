"""Account-lifecycle gates applied by ``get_current_active_user`` (FedRAMP AC-2 / IA-5 / AC-8).

Approval, expiry, login-banner acknowledgment and forced password change, plus the
audit/client-attribution helpers they share. ``dependencies.py`` imports every gate
into its own globals and calls them from there.
"""

import logging
from datetime import UTC
from datetime import datetime
from typing import cast

from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.auth_types import AUTH_TYPE_SERVICE
from app.core.config import settings
from app.core.exceptions import DomainError
from app.models.user import User

logger = logging.getLogger(__name__)


# ── account-lifecycle gate (FedRAMP AC-2 / IA-5) ────────────────────────────────
#
# ``must_change_password`` and ``account_expires_at`` were both written and never
# read: the admin "force change on next login" flag let the user sign in with the
# admin-chosen password and never prompted, and a time-boxed contractor account
# stayed usable forever. Both are enforced here, at the one dependency every
# user-facing route passes through.

#: Machine-readable codes carried in the 403 ``detail``. The SPA branches on
#: ``detail.code`` to render the forced-change screen; prose is not a contract,
#: and a client that has to string-match an English message breaks on rewording.
ERROR_CODE_PASSWORD_CHANGE_REQUIRED = "password_change_required"  # noqa: S105 - an API error code, not a credential
ERROR_CODE_ACCOUNT_EXPIRED = "account_expired"
ERROR_CODE_BANNER_ACKNOWLEDGMENT_REQUIRED = "banner_acknowledgment_required"
#: Account exists and its credential worked, but an administrator has not admitted
#: it yet (``v381``; see ``app/auth/approval.py``). Its own code rather than a reuse
#: of ``account_expired`` because the remedy is somebody else's action, not the
#: user's, and the SPA has to say so.
ERROR_CODE_ACCOUNT_PENDING_APPROVAL = "account_pending_approval"
#: An administrator refused the account. Distinct from the code above because
#: telling a rejected applicant they are "pending" is simply false, and because the
#: two are enforced under different conditions — see :func:`_enforce_approval`.
ERROR_CODE_ACCOUNT_REJECTED = "account_rejected"

#: Routes that stay reachable while ``must_change_password`` is set: the endpoint
#: that CLEARS the flag (``PUT /users/me`` — the self-service password change; its
#: GET twin is the caller's own profile, which the change screen renders), plus the
#: routes that end the session. Logout does not resolve through this dependency
#: today; it is listed so the exemption survives a refactor that gives it one.
#: Matched against the resolved route template, so a path parameter can never be
#: crafted to look like an exempt path.
PASSWORD_CHANGE_EXEMPT_PATHS = frozenset(
    {
        f"{settings.API_PREFIX}/users/me",
        f"{settings.API_PREFIX}/auth/logout",
        f"{settings.API_PREFIX}/auth/logout/all",
    }
)

#: Routes that stay reachable while the login banner is unacknowledged: the
#: endpoint that RECORDS the acknowledgment (without it the user can never clear
#: the gate), the banner text itself, and the routes that end the session. Same
#: route-template matching as above, for the same reason.
BANNER_EXEMPT_PATHS = frozenset(
    {
        f"{settings.API_PREFIX}/auth/banner",
        f"{settings.API_PREFIX}/auth/banner/acknowledge",
        f"{settings.API_PREFIX}/auth/logout",
        f"{settings.API_PREFIX}/auth/logout/all",
    }
)


def _route_path(request: HTTPConnection | None) -> str:
    """Return the matched route template for *request*.

    Falls back to the raw URL path when no route has been matched yet (and to
    an empty string for a request stand-in), which fails safe: an unknown path
    is not in the exempt set, so the caller is refused.
    """
    scope = getattr(request, "scope", None)
    route = scope.get("route") if isinstance(scope, dict) else None
    path = getattr(route, "path", None) or getattr(getattr(request, "url", None), "path", "") or ""
    return path.rstrip("/") if len(path) > 1 else path


def _lifecycle_client_info(request: HTTPConnection | None) -> tuple[str, str]:
    """Client IP / user agent for a lifecycle audit event, never raising.

    An audit record must not be the reason an authorization decision fails, so
    an unusual request object degrades to "unknown" instead of a 500.
    """
    try:
        return _get_client_info(request)
    except Exception:
        logger.debug("Could not resolve client info for lifecycle audit", exc_info=True)
        return "unknown", "unknown"


def _audit_lifecycle_denial(
    event_type: AuditEventType,
    user: User,
    request: HTTPConnection | None,
    error_code: str,
    details: dict,
) -> None:
    """Record an account-lifecycle access denial (FedRAMP AU-2)."""
    client_ip, user_agent = _lifecycle_client_info(request)
    audit_logger.log(
        event_type=event_type,
        outcome=AuditOutcome.FAILURE,
        user_id=getattr(user, "id", None),
        username=str(getattr(user, "email", "") or ""),
        source_ip=client_ip,
        user_agent=user_agent,
        error_code=error_code,
        details=details,
    )


def _expired_at(user: User) -> datetime | None:
    """``account_expires_at`` (timezone-aware) when it has passed, else ``None``."""
    expires_at = getattr(user, "account_expires_at", None)
    if expires_at is None:
        return None
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    return expires_at if datetime.now(UTC) >= expires_at else None


def _enforce_account_expiry(user: User, request: Request | None) -> None:
    """Refuse a time-boxed account past its ``account_expires_at``.

    Unconditional — unlike a forced password change there is no self-service
    remedy, so no route is exempt.

    Raises:
        HTTPException: 403 with ``detail.code == account_expired``.
    """
    expires_at = _expired_at(user)
    if expires_at is None:
        return

    _audit_lifecycle_denial(
        AuditEventType.AUTH_ACCOUNT_EXPIRED,
        user,
        request,
        error_code="ACCOUNT_EXPIRED",
        details={
            "trigger": "fixed_date",
            "expired_at": expires_at.isoformat(),
            "path": _route_path(request),
        },
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": ERROR_CODE_ACCOUNT_EXPIRED,
            "message": (
                f"This account expired on {expires_at.date().isoformat()}. "
                "Contact an administrator to extend it."
            ),
        },
    )


def _approval_refusal(user: User, db: Session) -> tuple[str, str] | None:
    """``(detail.code, message)`` when the approval gate refuses *user*, else ``None``.

    An ``approval_status`` outside the closed set is refused as a rejection: it has
    no self-service remedy either.

    Raises:
        HTTPException: 503 ``auth_config_unavailable`` for a pending account when the
            setting cannot be read.
    """
    from app.api.endpoints.auth.approval_gate import approval_enforced
    from app.auth.approval import is_pending
    from app.auth.approval import is_rejected
    from app.auth.approval import is_unrecognised

    if is_rejected(user) or is_unrecognised(user):
        return (
            ERROR_CODE_ACCOUNT_REJECTED,
            "This account was not approved. Contact an administrator.",
        )
    if is_pending(user) and approval_enforced(db):
        return (
            ERROR_CODE_ACCOUNT_PENDING_APPROVAL,
            "This account is awaiting administrator approval.",
        )
    return None


def admitted_on_optional_auth(user: User, request: HTTPConnection | None, db: Session) -> bool:
    """Whether an optional-auth path may treat *user* as signed in.

    The optional-auth dependency, the capability gate's staff bypass and the WebSocket
    handshake serve a caller this refuses as anonymous: an account that
    ``get_current_active_user`` would refuse on the same route is never an
    authenticated caller anywhere. Every gate that dependency applies is asked, in the
    same order, through the same predicates; a new gate there belongs here too.

    The approval, expiry, banner and password-change gates are answered without
    raising or auditing, because these paths run on every page load and the strict
    dependency audits the same account's next request. The proxy-identity check runs
    for real (it revokes and audits): a session known to belong to nobody is ended
    wherever it shows up. A setting that cannot be read refuses rather than admits.

    Args:
        user: The account the credential resolved to.
        request: The HTTP request or WebSocket; its matched route decides the
            banner and password-change exemptions, exactly as for the strict path.
        db: The request's session.
    """
    if not getattr(user, "is_active", False):
        return False
    # Imported here: external_token imports this module at load time.
    from app.api.endpoints.auth.external_token import _enforce_proxy_identity_consistency

    try:
        _enforce_proxy_identity_consistency(user, request, db)
        return not (
            _approval_refusal(user, db) is not None
            or _expired_at(user) is not None
            or _banner_refusal_reason(user, request, db) is not None
            or _password_change_owed(user, request)
        )
    except (HTTPException, DomainError):
        # A refusal the strict path would raise (proxy mismatch, an unreadable
        # approval setting). Anything else propagates; every caller serves it as
        # anonymous.
        return False


def _enforce_approval(user: User, request: Request | None, db: Session) -> None:
    """Refuse an account an administrator has not admitted (or has refused).

    The two states are enforced under deliberately different conditions:

    * ``pending`` only bites while ``require_account_approval`` is on. Turning the
      setting off is the operator's escape hatch — it releases a queue they no
      longer want to work through — and leaving pending accounts stranded after
      the policy was withdrawn would make the control hard to reverse.
    * ``rejected`` bites unconditionally. It is a decision about one account, like
      deactivation, not a policy that can be switched off underneath it.

    No route is exempt: unlike a forced password change there is nothing the user
    can do, so routing them anywhere would only reach a screen that cannot help.

    Args:
        user: The authenticated account.
        request: Used for the audit record's client attribution.
        db: Session used to resolve the setting (already open for this request).

    Raises:
        HTTPException: 403 with ``detail.code`` ``account_pending_approval`` or
            ``account_rejected``; 503 ``auth_config_unavailable`` for a pending
            account when the setting cannot be read.
    """
    refusal = _approval_refusal(user, db)
    if refusal is None:
        return
    code, message = refusal

    # Audited, unlike the banner gate: it fires only for individually flagged
    # accounts, so volume is bounded, and an operator reviewing the queue wants it.
    _audit_lifecycle_denial(
        AuditEventType.AUTH_ACCOUNT_DISABLED,
        user,
        request,
        error_code=code.upper(),
        details={
            # Read directly: _approval_refusal refuses only an account whose status is present.
            "approval_status": str(user.approval_status),
            "path": _route_path(request),
        },
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={"code": code, "message": message},
    )


def _password_change_owed(user: User, request: HTTPConnection | None) -> bool:
    """Whether *user* owes a password change that bars the route *request* matched."""
    # A service account has no password to rotate (issue #1393).
    if getattr(user, "auth_type", None) == AUTH_TYPE_SERVICE:
        return False
    if not getattr(user, "must_change_password", False):
        return False
    return _route_path(request) not in PASSWORD_CHANGE_EXEMPT_PATHS


def _enforce_password_change(user: User, request: Request | None) -> None:
    """Confine a caller flagged ``must_change_password`` to the change endpoint.

    Raises:
        HTTPException: 403 with ``detail.code == password_change_required``.
    """
    if not _password_change_owed(user, request):
        return

    _audit_lifecycle_denial(
        AuditEventType.AUTH_PASSWORD_EXPIRED,
        user,
        request,
        error_code="PASSWORD_CHANGE_REQUIRED",
        details={"reason": "must_change_password", "path": _route_path(request)},
    )
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": ERROR_CODE_PASSWORD_CHANGE_REQUIRED,
            "message": "You must change your password before continuing.",
        },
    )


#: The last successful :func:`_banner_requirement` read in this process, for its
#: failed-read path. Per process, like ``services/system/settings_cache.py``.
_last_banner_read: tuple[bool, datetime | None] | None = None


def _banner_requirement(db: Session | None) -> tuple[bool, datetime | None]:
    """Return ``(banner_enabled, text_last_changed_at)`` for this deployment.

    Reads the two ``auth_config`` rows in one query — the same DB-over-.env
    precedence the banner endpoints use, so a banner enabled in the admin UI is
    enforced, not just displayed.

    The answer is kept in the process-level auth settings cache
    (``auth/process_auth_settings.py``, key ``LOGIN_BANNER_STATE_KEY``): this runs on
    every authenticated request, and the two rows change only when an administrator
    edits the banner. ``AuthConfigService.set_config`` publishes the edited row, which
    drops the cached pair, so this process enforces the change on its next request;
    other API processes within ``AUTH_CONFIG_CACHE_SECONDS``, the staleness every
    process-level auth setting already accepts. A miss is read with the request's own
    session, never a second pooled connection.

    ``text_last_changed_at`` is the ``login_banner_text`` row's ``updated_at``,
    which is what makes an acknowledgment expire when the wording changes; see
    :func:`_enforce_banner_acknowledgment`. It is ``None`` when the text comes
    from ``.env`` (no row, hence no change history — and an ``.env`` edit needs a
    restart anyway).

    Args:
        db: Database session, or anything without a ``query`` when none is
            available. Falls back to the environment values rather than raising:
            this runs on every authenticated request.

    Returns:
        Whether the banner is enabled, and when its text last changed. When the
        read fails, the banner is required if ``.env`` enables it OR the last
        successful read in this process did: an outage must not switch the gate
        off for a banner enabled only in the admin UI, and a deployment that never
        enabled it must not have its users held at a banner nobody can show them.
        A database overload (pool timeout, statement timeout, request deadline) is
        not a failed read: it propagates and the request is answered 503.
    """
    global _last_banner_read

    if db is None or not hasattr(db, "query"):
        return settings.LOGIN_BANNER_ENABLED, None

    from app.auth.process_auth_settings import LOGIN_BANNER_STATE_KEY
    from app.auth.process_auth_settings import lookup_process_auth_setting
    from app.auth.process_auth_settings import publish_process_auth_setting

    cached = lookup_process_auth_setting(LOGIN_BANNER_STATE_KEY)
    if cached is not None:
        return cast(tuple[bool, datetime | None], cached)

    try:
        from app.auth.auth_config_queries import get_configs_by_keys

        rows = get_configs_by_keys(db, ("login_banner_enabled", "login_banner_text"))
    except Exception as exc:
        from app.core.db_overload import reraise_db_overload

        reraise_db_overload(exc)
        from app.auth.auth_settings import CONFIG_FALLBACK_LOG
        from app.auth.auth_settings import count_config_fallback

        logger.warning(
            CONFIG_FALLBACK_LOG,
            "login_banner",
            "the last value read, else the .env value",
            exc_info=True,
        )
        count_config_fallback()
        if _last_banner_read is not None and _last_banner_read[0]:
            return _last_banner_read
        return settings.LOGIN_BANNER_ENABLED, None

    enabled_row = rows.get("login_banner_enabled")
    if enabled_row is None or enabled_row.config_value is None:
        enabled = settings.LOGIN_BANNER_ENABLED
    else:
        from app.auth.auth_config_service import BOOL_TRUE_VALUES

        enabled = str(enabled_row.config_value).strip().lower() in BOOL_TRUE_VALUES

    text_row = rows.get("login_banner_text")
    _last_banner_read = (enabled, getattr(text_row, "updated_at", None))
    publish_process_auth_setting(LOGIN_BANNER_STATE_KEY, _last_banner_read)
    return _last_banner_read


def _banner_refusal_reason(user: User, request: HTTPConnection | None, db: Session) -> str | None:
    """Why the banner gate refuses *user* on the route *request* matched, else ``None``.

    ``"never_acknowledged"`` or ``"banner_text_changed"``; see
    :func:`_enforce_banner_acknowledgment` for why a text change re-asks.
    """
    # AC-8 consent is a human control; a service account has no person to consent (#1393).
    if getattr(user, "auth_type", None) == AUTH_TYPE_SERVICE:
        return None
    enabled, text_changed_at = _banner_requirement(db)
    if not enabled or _route_path(request) in BANNER_EXEMPT_PATHS:
        return None

    acknowledged_at = getattr(user, "banner_acknowledged_at", None)
    if acknowledged_at is None:
        return "never_acknowledged"
    if acknowledged_at.tzinfo is None:
        acknowledged_at = acknowledged_at.replace(tzinfo=UTC)
    changed_at = text_changed_at
    if changed_at is not None and changed_at.tzinfo is None:
        changed_at = changed_at.replace(tzinfo=UTC)
    if changed_at is None or acknowledged_at >= changed_at:
        return None
    return "banner_text_changed"


def _enforce_banner_acknowledgment(user: User, request: Request | None, db: Session) -> None:
    """Confine a caller who has not accepted the login banner (FedRAMP AC-8).

    ``banner_acknowledged_at`` was written by ``POST /auth/banner/acknowledge``
    — whose own docstring says it "must be called after login before granting
    full access" — and read by **nothing**. The SPA approximated the control with
    a ``sessionStorage`` flag, which clears per tab, is trivially removed, and
    never reaches the server at all, so the consent AC-8 requires was never
    actually a precondition for anything.

    An acknowledgment **expires when the banner text changes.** A user who
    accepted "UNCLASSIFIED — monitoring in effect" has not accepted a later
    "SECRET — no personal use"; treating the old click as consent to new wording
    is precisely the thing the control exists to prevent, and an admin editing
    the banner is a deliberate act with an obvious expectation. The comparison is
    against the ``login_banner_text`` row's ``updated_at``, so it costs no schema
    and no extra query.

    Raises:
        HTTPException: 403 with ``detail.code == banner_acknowledgment_required``.
    """
    reason = _banner_refusal_reason(user, request, db)
    if reason is None:
        return

    # Deliberately NOT audited. Unlike the two gates above — which fire for one
    # flagged account at a time — this refuses every request of every session
    # until the user clicks through, so per-request events would swamp the
    # OpenSearch audit index. The AC-8 artefact is the acknowledgment itself,
    # which `POST /auth/banner/acknowledge` already records.
    logger.debug("Banner acknowledgment required for user %s (%s)", user.id, reason)
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail={
            "code": ERROR_CODE_BANNER_ACKNOWLEDGMENT_REQUIRED,
            "message": "You must acknowledge the login banner before continuing.",
            "reason": reason,
        },
    )


def _get_client_info(request: HTTPConnection | None) -> tuple[str, str]:
    """Extract client IP and user agent from request.

    Args:
        request: FastAPI request object, or ``None`` where none is in scope.

    Returns:
        Tuple of (client_ip, user_agent); ``("unknown", "unknown")`` when *request* is
        ``None``. Callers audit from service-layer and background paths that genuinely
        have no request, and an audit record that cannot resolve an address must never
        turn the operation it is recording into a 500.
    """
    if request is None:
        return "unknown", "unknown"

    # Resolve through the trusted-proxy chain, not the raw peer: behind a reverse proxy
    # request.client.host is the PROXY, so every audited login recorded the proxy's
    # address instead of the user's (issue #284 A0.5).
    from app.utils.client_ip import resolve_client_ip

    client_ip = resolve_client_ip(request)
    user_agent = request.headers.get("User-Agent", "unknown")
    return client_ip, user_agent

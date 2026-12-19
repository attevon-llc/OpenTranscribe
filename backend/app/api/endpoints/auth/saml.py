"""SAML 2.0 SP endpoints: metadata, SSO (SP-initiated), ACS, and SLS.

Unlike the OIDC flow, ACS and SLS are **browser POST/redirect targets the IdP talks
to directly** — there is no SPA JavaScript in that leg of the round trip, so these
handlers finish by issuing an HTTP redirect to the SPA with the session already
established via httpOnly cookies, not by returning JSON for a `fetch()` caller.

The handlers are ``async def`` only because python3-saml needs the parsed form, which
Starlette exposes as ``await request.form()``. Everything else they do — config load
(~19 queries), python3-saml, the user sync, lockout (Redis), audit and session rows —
is synchronous, so it is pushed to the threadpool with ``run_in_threadpool``; run
inline it blocked the event loop for every other request (issue #997).
"""

import json
import logging
from datetime import timedelta
from urllib.parse import urlencode
from urllib.parse import urlparse

from fastapi import APIRouter
from fastapi import Depends
from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse
from fastapi.responses import Response
from onelogin.saml2.auth import OneLogin_Saml2_Auth
from onelogin.saml2.errors import OneLogin_Saml2_Error
from onelogin.saml2.errors import OneLogin_Saml2_ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.endpoints.auth.lifecycle_gates import _get_client_info
from app.api.endpoints.auth.login_completion import _check_mfa_requirement
from app.api.endpoints.auth.login_completion import record_successful_login
from app.api.rate_limit import get_auth_rate_limit
from app.api.rate_limit import limiter
from app.api.response_docs import body_response
from app.api.saml_request import saml_request_data
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.auth.direct_auth import create_access_token as direct_create_token
from app.auth.lockout import check_and_record_attempt
from app.auth.revocation_error import RevocationError
from app.auth.saml.assertion import extract_saml_user_data
from app.auth.saml.config import SAMLConfig
from app.auth.saml.provisioning import sync_saml_user_to_db
from app.auth.saml.sp import build_auth
from app.auth.token_service import token_service
from app.core.config import settings
from app.core.exceptions import DomainError
from app.db.base import get_db

router = APIRouter()

logger = logging.getLogger(__name__)

#: Audit ``auth_method`` for every event this module writes.
AUTH_METHOD = "saml"

#: Where the browser lands after a successful ACS — the SPA's root, same as every
#: other cookie-based login completes to. SAML has no equivalent of OIDC's
#: SPA-owned `/login?code=...` callback route to redirect through instead.
_POST_LOGIN_REDIRECT = "/"


def _sanitize_relay_state(relay_state: str | None) -> str:
    r"""Reduce an IdP-supplied ``RelayState`` to a safe same-origin redirect path.

    RelayState is IdP-controlled input, echoed back to us at the end of the ACS
    round trip. A bare ``.startswith("/")`` check is NOT enough: ``"//evil.com"``
    and ``"/\evil.com"`` both start with ``"/"`` yet a browser resolves either as
    a protocol-relative / scheme-relative *absolute* URL (RFC 3986, and the
    backslash-as-slash normalization every major browser applies per the WHATWG
    URL spec) — so passing either straight into ``RedirectResponse`` carries the
    browser off-site immediately AFTER the auth cookies are set, i.e. an
    authenticated open redirect. Require an honest same-origin path: it must
    start with a single ``/``, not the ``//`` or ``/\`` spellings that resolve
    to a host, and ``urlparse`` must find no scheme and no netloc.

    Args:
        relay_state: The raw ``RelayState`` value from the ACS POST body, or None.

    Returns:
        The relay state itself when it is a safe same-origin path, else
        ``_POST_LOGIN_REDIRECT``.
    """
    if not relay_state:
        return _POST_LOGIN_REDIRECT
    if not relay_state.startswith("/") or relay_state.startswith(("//", "/\\")):
        return _POST_LOGIN_REDIRECT
    parsed = urlparse(relay_state)
    if parsed.scheme or parsed.netloc:
        return _POST_LOGIN_REDIRECT
    return relay_state


def _require_enabled_config(
    db: Session, disabled_status: int = status.HTTP_400_BAD_REQUEST
) -> SAMLConfig:
    cfg = SAMLConfig.from_db(db)
    if not cfg.enabled:
        raise HTTPException(
            status_code=disabled_status,
            detail="SAML authentication is not enabled",
        )
    return cfg


#: One answer for every way python3-saml can reject this SP's configuration. The
#: library's message names the missing settings; that belongs in the log for the
#: operator, not in an anonymous response.
_MISCONFIGURED_DETAIL = "SAML authentication is not correctly configured"


def _build_auth(request_data: dict, cfg: SAMLConfig) -> OneLogin_Saml2_Auth:
    """:func:`build_auth`, with a rejected configuration mapped to 503.

    SAML can be enabled with settings python3-saml refuses (a missing IdP URL or
    certificate). That is an operator problem, so it is a 503 and one log line —
    not an unhandled 500 with a traceback on every anonymous hit (issue #998).
    """
    try:
        return build_auth(request_data, cfg)
    except OneLogin_Saml2_Error as e:
        logger.error("SAML is enabled but its configuration is invalid: %s", e)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=_MISCONFIGURED_DETAIL
        ) from None


@router.get(
    "/saml/metadata",
    response_class=Response,
    responses=body_response("The service-provider metadata document.", "application/xml"),
)
async def saml_metadata(request: Request, db: Session = Depends(get_db)) -> Response:
    """Serve this SP's metadata XML, for the IdP administrator to import.

    Public and unauthenticated by necessity — an IdP admin fetches this once, out
    of band, to configure the SP side of the trust relationship. It carries no
    secret: entity id, ACS/SLS URLs, and (if configured) the SP's public signing
    certificate only, never the private key.

    404 when SAML is disabled: there is no SP to describe (issue #998).
    """
    request_data = await saml_request_data(request)
    return await run_in_threadpool(_saml_metadata, request_data, db)


def _saml_metadata(request_data: dict, db: Session) -> Response:
    cfg = _require_enabled_config(db, disabled_status=status.HTTP_404_NOT_FOUND)
    auth = _build_auth(request_data, cfg)
    settings_obj = auth.get_settings()
    try:
        metadata = settings_obj.get_sp_metadata()
        errors = settings_obj.validate_metadata(metadata)
    except OneLogin_Saml2_Error as e:
        errors = [str(e)]
    if errors:
        logger.error("SAML SP metadata is invalid: %s", errors)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="SAML SP metadata could not be generated",
        )
    return Response(content=metadata, media_type="application/xml")


@router.get("/saml/login", status_code=status.HTTP_302_FOUND, response_class=RedirectResponse)
@limiter.limit(get_auth_rate_limit())
async def saml_login(
    request: Request, response: Response, db: Session = Depends(get_db)
) -> RedirectResponse:
    """Initiate SP-initiated SSO: redirect the browser to the IdP's SSO endpoint."""
    cfg = await run_in_threadpool(_require_enabled_config, db)
    request_data = await saml_request_data(request)
    return await run_in_threadpool(_saml_login_redirect, request_data, cfg)


def _saml_login_redirect(request_data: dict, cfg: SAMLConfig) -> RedirectResponse:
    auth = _build_auth(request_data, cfg)
    redirect_url = auth.login(return_to=_POST_LOGIN_REDIRECT)
    return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)


@router.post("/saml/acs", status_code=status.HTTP_302_FOUND, response_class=RedirectResponse)
@limiter.limit(get_auth_rate_limit())
async def saml_acs(request: Request, response: Response, db: Session = Depends(get_db)) -> Response:
    """Assertion Consumer Service: the IdP POSTs the SAMLResponse here.

    Signature verification, timing/audience/destination checks and (if configured)
    assertion decryption are all python3-saml's — this handler only reads the
    result. Runs whether the flow was SP- or IdP-initiated, since neither this SP
    nor the browser can distinguish the two on the wire.
    """
    client_ip, user_agent = _get_client_info(request)
    cfg = await run_in_threadpool(_require_enabled_config, db)
    request_data = await saml_request_data(request)
    return await run_in_threadpool(
        _complete_saml_acs, request, db, cfg, request_data, client_ip, user_agent
    )


def _complete_saml_acs(
    request: Request,
    db: Session,
    cfg: SAMLConfig,
    request_data: dict,
    client_ip: str,
    user_agent: str,
) -> Response:
    """The synchronous remainder of :func:`saml_acs`, run in the threadpool."""
    auth = _build_auth(request_data, cfg)

    auth.process_response()
    errors = auth.get_errors()
    if errors or not auth.is_authenticated():
        reason = auth.get_last_error_reason()
        logger.warning("SAML assertion rejected: %s (%s)", errors, reason)
        # No verified identity exists yet, so this shares the "unknown" bucket
        # with every other pre-identity refusal below — mirrors proxy_login's
        # unattributable-assertion bucket. Retries against a forged/expired
        # assertion still throttle.
        check_and_record_attempt("unknown", success=False)
        audit_logger.log_login_failure(
            username="unknown",
            source_ip=client_ip,
            user_agent=user_agent,
            error_code="INVALID_ASSERTION",
            auth_method=AUTH_METHOD,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid SAML assertion",
        )

    saml_data = extract_saml_user_data(auth, cfg)
    if not saml_data["saml_subject"]:
        logger.warning("SAML assertion carried no NameID")
        check_and_record_attempt("unknown", success=False)
        audit_logger.log_login_failure(
            username="unknown",
            source_ip=client_ip,
            user_agent=user_agent,
            error_code="MISSING_NAMEID",
            auth_method=AUTH_METHOD,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid SAML assertion",
        )

    # sync_saml_user_to_db runs admission (allow/block groups) before creating or
    # linking any row — see its docstring for why that ordering matters.
    user = sync_saml_user_to_db(db, saml_data, cfg)

    if not user.is_active:
        logger.warning(f"SAML user account is inactive: {saml_data['saml_subject']}")
        check_and_record_attempt(saml_data.get("email", "unknown"), success=False)
        audit_logger.log_login_failure(
            username=saml_data.get("email", "unknown"),
            source_ip=client_ip,
            user_agent=user_agent,
            error_code="INACTIVE_USER",
            auth_method=AUTH_METHOD,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Inactive user account",
        )

    # FedRAMP IA-2: an already-MFA-enrolled user must not get a full session
    # through this path just because it skips the local-password form. Unlike
    # PKI/OIDC (whose native factor IS the second factor, per
    # _check_mfa_requirement's own exemption), a SAML-asserted identity is not
    # exempt, so any TOTP the account has enrolled must still be verified —
    # exactly as it would be on /token. This handler has no SPA JavaScript in
    # this leg of the round trip, so there is no JSON response to hand back;
    # redirect to the SPA's login page carrying the same half-token/flags the
    # local flow returns in its JSON body, and issue no session cookies.
    mfa_response = _check_mfa_requirement(
        db, user, str(user.uuid), str(user.role), actual_auth_method=AUTH_METHOD
    )
    if mfa_response:
        mfa_body = json.loads(bytes(mfa_response.body))
        query = {"mfa_token": mfa_body["mfa_token"]}
        if mfa_body.get("mfa_enrollment_required"):
            query["mfa_enrollment_required"] = "true"
        else:
            query["mfa_required"] = "true"
        redirect_url = "/login?" + urlencode(query)
        return RedirectResponse(url=redirect_url, status_code=status.HTTP_302_FOUND)

    # Clears whatever failure count this identifier had accrued — the same
    # clear-on-success semantics /token gives a local password login.
    check_and_record_attempt(user.email, success=True)

    access_token_expires = timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES)
    token_data = {"sub": str(user.uuid), "role": user.role}
    access_token = direct_create_token(data=token_data, expires_delta=access_token_expires)

    audit_logger.log_login_success(
        user_id=user.id,
        username=user.email,
        source_ip=client_ip,
        user_agent=user_agent,
        auth_method=AUTH_METHOD,
        details={"groups": saml_data["groups"]},
    )

    record_successful_login(user)
    logger.info(f"SAML authentication successful for user: {user.email}")

    refresh_token, _session_row = token_service.create_refresh_token(
        db=db,
        user_id=user.id,
        user_uuid=str(user.uuid),
        role=str(user.role),
        user_agent=user_agent,
        ip_address=client_ip,
    )

    redirect_to = _sanitize_relay_state(request_data["post_data"].get("RelayState"))

    response = RedirectResponse(url=redirect_to, status_code=status.HTTP_302_FOUND)
    from app.api.cookies import set_auth_cookies

    set_auth_cookies(response, access_token, refresh_token, request)
    return response


@router.get("/saml/sls", status_code=status.HTTP_302_FOUND, response_class=RedirectResponse)
@router.post("/saml/sls", status_code=status.HTTP_302_FOUND, response_class=RedirectResponse)
@limiter.limit(get_auth_rate_limit())
async def saml_sls(request: Request, response: Response, db: Session = Depends(get_db)) -> Response:
    """Single Logout Service.

    Handles an IdP-initiated LogoutRequest (front-channel redirect binding — the
    browser is present, so the current session's own cookies are what gets
    revoked) and a LogoutResponse returned from an IdP after this SP itself
    requested logout.

    **Scope note:** this SP does not track ``(NameID, SessionIndex)`` per session
    (that needs a schema change beyond this revision — see the module docstring in
    ``auth/saml/provisioning.py`` for the same kind of explicitly deferred scope),
    so SP-initiated logout only terminates the local session; it does not send the
    IdP a LogoutRequest of its own. IdP-initiated logout is fully handled: the
    local session tied to the browser's own cookies is revoked either way.
    """
    client_ip, user_agent = _get_client_info(request)
    cfg = await run_in_threadpool(_require_enabled_config, db)
    request_data = await saml_request_data(request)
    return await run_in_threadpool(
        _complete_saml_sls, request, db, cfg, request_data, client_ip, user_agent
    )


def _complete_saml_sls(
    request: Request,
    db: Session,
    cfg: SAMLConfig,
    request_data: dict,
    client_ip: str,
    user_agent: str,
) -> Response:
    """The synchronous remainder of :func:`saml_sls`, run in the threadpool."""
    auth = _build_auth(request_data, cfg)

    from app.api.cookies import clear_auth_cookies
    from app.api.cookies import get_access_token_from_cookie
    from app.api.cookies import get_refresh_token_from_cookie

    revocation_failed = False
    processing_failed = False

    def _revoke_current_session() -> None:
        # The IdP exchange must still complete when a revocation cannot be
        # recorded, so a failure is remembered for the audit record instead of
        # being raised into python3-saml.
        nonlocal revocation_failed
        refresh_value = get_refresh_token_from_cookie(request)
        if refresh_value:
            payload, refresh_row = token_service.verify_refresh_token(db, refresh_value)
            if payload and refresh_row:
                try:
                    token_service.revoke_token(db, str(refresh_row.jti), refresh_row.expires_at)
                except RevocationError:
                    revocation_failed = True
        access_value = get_access_token_from_cookie(request)
        if access_value:
            from app.auth.token_verify import verify_token

            try:
                access_payload = verify_token(access_value, expected_type=None)
            except (HTTPException, DomainError):
                logger.debug("SAML SLO: access cookie not verifiable, nothing to revoke")
                return
            jti = access_payload.get("jti")
            if jti:
                try:
                    token_service.revoke_token(db, jti)
                except RevocationError:
                    revocation_failed = True

    try:
        redirect_url = auth.process_slo(delete_session_cb=_revoke_current_session)
    except (OneLogin_Saml2_Error, OneLogin_Saml2_ValidationError, SQLAlchemyError) as e:
        logger.warning("SAML SLO processing failed: %s", e, exc_info=True)
        redirect_url = None
        processing_failed = True

    errors = auth.get_errors()
    if errors:
        logger.warning("SAML SLO errors: %s", errors)

    slo_failed = bool(errors) or revocation_failed or processing_failed
    audit_logger.log(
        event_type=AuditEventType.AUTH_LOGOUT,
        outcome=AuditOutcome.FAILURE if slo_failed else AuditOutcome.SUCCESS,
        source_ip=client_ip,
        user_agent=user_agent,
        details={
            "all_sessions": False,
            "auth_method": AUTH_METHOD,
            "revocation_failed": revocation_failed,
            "processing_failed": processing_failed,
        },
    )

    response = RedirectResponse(
        url=redirect_url or _POST_LOGIN_REDIRECT, status_code=status.HTTP_302_FOUND
    )
    clear_auth_cookies(response)
    return response

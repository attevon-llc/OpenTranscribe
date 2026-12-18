"""Resolve an ``otst_`` bearer token into its service account, or refuse (issue #1393).

The only way a service token becomes a principal. Order (design section 3): authenticate
(401), rate limit (429), scope (403), in-flight jobs for submit routes (429).

**Closed by default.** ``required_scopes`` is the union of scopes the route declared with
``Security(..., scopes=[...])`` on the path to ``get_current_user`` (FastAPI ``SecurityScopes``,
<https://fastapi.tiangolo.com/advanced/security/oauth2-scopes/>). A route that declares none,
which is every route written with plain ``Depends``, refuses every service token.

Refusals follow RFC 6750 section 3: 401 carries ``WWW-Authenticate: Bearer
error="invalid_token"``, 403 for a missing scope carries ``error="insufficient_scope"`` and the
scopes required (section 3.1). 429 carries ``Retry-After`` (RFC 6585 section 4, RFC 9110
section 10.2.3). The token itself is never logged and never placed in an audit event.
"""

from __future__ import annotations

import logging

from fastapi import HTTPException
from fastapi import Request
from fastapi import status
from sqlalchemy.orm import Session

from app.api.endpoints.auth.lifecycle_gates import _lifecycle_client_info
from app.api.endpoints.auth.lifecycle_gates import _route_path
from app.api.rate_limit import hit_keyed_limit
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.constants.accounts import SERVICE_TOKEN_CONCURRENCY_RETRY_AFTER_SECONDS
from app.core.constants.accounts import SERVICE_TOKEN_REFUSAL_AUDIT_PER_MINUTE
from app.core.service_scopes import SCOPE_MEDIA_SUBMIT
from app.models.service_token import ServiceToken
from app.models.user import User
from app.services.accounts import service_token_queries
from app.services.accounts import service_token_service
from app.services.accounts.service_token_service import VerifyOutcome

logger = logging.getLogger(__name__)

_INVALID_MESSAGE = "The service token is not valid."
_BEARER_INVALID = 'Bearer error="invalid_token"'

#: outcome -> (detail.code, message, audit reason, metric outcome). ``None`` code: the
#: shared, uninformative refusal (malformed, unknown and bad secret look the same).
_REFUSALS: dict[VerifyOutcome, tuple[str, str, str | None, str]] = {
    VerifyOutcome.MALFORMED: ("service_token_invalid", _INVALID_MESSAGE, None, "invalid"),
    VerifyOutcome.UNKNOWN: ("service_token_invalid", _INVALID_MESSAGE, None, "invalid"),
    VerifyOutcome.DIGEST_MISMATCH: (
        "service_token_invalid",
        _INVALID_MESSAGE,
        "bad_secret",
        "invalid",
    ),
    VerifyOutcome.EXPIRED: (
        "service_token_expired",
        "The service token has expired.",
        "expired",
        "expired",
    ),
    VerifyOutcome.REVOKED: (
        "service_token_revoked",
        "The service token has been revoked.",
        "revoked",
        "revoked",
    ),
    VerifyOutcome.OWNER_INACTIVE: (
        "service_token_owner_inactive",
        "The service account of this token is deactivated.",
        "owner_inactive",
        "owner_inactive",
    ),
}


def record_outcome(outcome: str) -> None:
    """Count one service-token request by outcome. Never raises into the auth path."""
    try:
        from app.core.metrics import service_token_requests_total

        service_token_requests_total.labels(outcome=outcome).inc()
    except (ImportError, ValueError):
        logger.debug("Could not record the service token metric", exc_info=True)


def _audit_refusal(
    request: Request,
    token: ServiceToken,
    owner: User,
    reason: str,
    extra: dict[str, object] | None = None,
) -> None:
    """Audit a refusal of a token whose row exists, at most N per token per minute."""
    if hit_keyed_limit(
        "service_token_refusal_audit", str(token.uuid), SERVICE_TOKEN_REFUSAL_AUDIT_PER_MINUTE
    ):
        return
    client_ip, user_agent = _lifecycle_client_info(request)
    audit_logger.log(
        event_type=AuditEventType.SERVICE_TOKEN_REFUSED,
        outcome=AuditOutcome.FAILURE,
        user_id=owner.id,
        username=str(owner.email),
        source_ip=client_ip,
        user_agent=user_agent,
        error_code=reason,
        details={
            "token_uuid": str(token.uuid),
            "reason": reason,
            "method": request.method,
            "route": _route_path(request),
            **(extra or {}),
        },
    )


def _refuse(
    status_code: int, code: str, message: str, headers: dict[str, str], **extra: object
) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"code": code, "message": message, **extra},
        headers=headers,
    )


def authenticate_service_token(
    request: Request, db: Session, raw: str, required_scopes: list[str]
) -> User:
    """Return the service account a valid token names, or raise the documented refusal.

    Args:
        request: The request; ``request.state`` receives the owner and token ids.
        db: The request session. Committed once (``last_used_at``) before returning.
        raw: The bearer value, already known to start with ``otst_``.
        required_scopes: The scopes the route declared (``SecurityScopes.scopes``).

    Raises:
        HTTPException: 401, 403 or 429 as described in the module docstring.
    """
    result = service_token_service.verify(db, raw)
    if result.outcome is not VerifyOutcome.OK:
        code, message, reason, metric = _REFUSALS[result.outcome]
        record_outcome(metric)
        if reason is not None and result.token is not None and result.owner is not None:
            _audit_refusal(request, result.token, result.owner, reason)
        else:
            logger.warning("Refused an unknown or malformed service token")
        raise _refuse(
            status.HTTP_401_UNAUTHORIZED, code, message, {"WWW-Authenticate": _BEARER_INVALID}
        )
    token, owner = result.token, result.owner
    if token is None or owner is None:  # an OK result always carries both
        raise _refuse(
            status.HTTP_401_UNAUTHORIZED,
            "service_token_invalid",
            _INVALID_MESSAGE,
            {"WWW-Authenticate": _BEARER_INVALID},
        )
    token_uuid = str(token.uuid)

    retry = hit_keyed_limit("service_token", token_uuid, token.rate_limit_per_minute)
    if retry is not None:
        record_outcome("rate_limited")
        logger.warning("Service token %s exceeded its rate limit", token_uuid)
        raise _refuse(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "service_token_rate_limited",
            "Too many requests for this service token.",
            {
                "Retry-After": str(retry),
                "X-RateLimit-Limit": f"{token.rate_limit_per_minute}/minute",
            },
        )

    if not required_scopes:
        record_outcome("route_refused")
        _audit_refusal(request, token, owner, "route_not_permitted")
        raise _refuse(
            status.HTTP_403_FORBIDDEN,
            "service_token_route_not_permitted",
            "Service tokens cannot call this route.",
            {},
        )
    missing = sorted(set(required_scopes) - set(token.scopes))
    if missing:
        record_outcome("scope_refused")
        _audit_refusal(
            request, token, owner, "scope_required", {"required_scopes": sorted(required_scopes)}
        )
        scope_param = " ".join(sorted(required_scopes))
        raise _refuse(
            status.HTTP_403_FORBIDDEN,
            "service_token_scope_required",
            "The service token lacks a scope this route requires.",
            {"WWW-Authenticate": f'Bearer error="insufficient_scope", scope="{scope_param}"'},
            required_scopes=sorted(required_scopes),
        )

    if SCOPE_MEDIA_SUBMIT in required_scopes:
        # A soft cap: two parallel submits can both pass the count before either inserts, so a
        # burst can overshoot by (parallel requests - 1). Accepted: the cap exists for GPU
        # fairness and a strict one would hold a lock across the auth dependency and the
        # handler's insert, two transactions (app/db/CLAUDE.md, request connection lifecycle).
        in_flight = service_token_queries.count_in_flight_files(db, owner.id)
        if in_flight >= token.max_concurrent_jobs:
            record_outcome("concurrency_limited")
            raise _refuse(
                status.HTTP_429_TOO_MANY_REQUESTS,
                "service_token_concurrency_limit",
                "This service token already has the maximum number of jobs in flight.",
                {"Retry-After": str(SERVICE_TOKEN_CONCURRENCY_RETRY_AFTER_SECONDS)},
                limit=token.max_concurrent_jobs,
                in_flight=in_flight,
            )

    service_token_queries.touch_last_used(db, token.id)
    db.commit()
    record_outcome("ok")
    request.state.user_id = owner.id
    request.state.org_id = None
    request.state.service_token_uuid = token_uuid
    return owner

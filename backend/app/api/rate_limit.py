"""Rate limiting for authentication endpoints.

Uses slowapi with Redis backend for distributed rate limiting.
Falls back to in-memory storage if Redis is unavailable.

Configuration is managed via settings:
- RATE_LIMIT_AUTH_PER_MINUTE: Rate limit for auth endpoints (default: 10)
- RATE_LIMIT_API_PER_MINUTE: Rate limit for general API endpoints (default: 100)
- RATE_LIMIT_AUTH_METHODS_PER_MINUTE: Rate limit for GET /auth/methods (default: 60)
- RATE_LIMIT_LLM_OUTBOUND_PER_MINUTE: Rate limit for handlers that fetch a caller-supplied
  LLM base_url (default: 10)
- RATE_LIMIT_DIRECTORY_PER_MINUTE: Rate limit for GET /users/search (default: 60)
- RATE_LIMIT_SEARCH_PER_MINUTE: Rate limit for GET /search (default: 30)
- RATE_LIMIT_ENABLED: Enable/disable rate limiting (default: True)
- RATE_LIMIT_TRUSTED_PROXIES: Comma-separated list of trusted proxy IPs/CIDRs
"""

import functools
import hashlib
import logging
import math
import time
from collections.abc import Callable
from urllib.parse import parse_qsl
from urllib.parse import urlencode
from urllib.parse import urlsplit
from urllib.parse import urlunsplit

import redis
from fastapi import Request
from fastapi import Response
from limits import RateLimitItemPerMinute
from limits.errors import ConfigurationError
from limits.errors import StorageError
from limits.storage import MemoryStorage
from limits.strategies import FixedWindowRateLimiter
from limits.strategies import RateLimiter
from slowapi import Limiter
from slowapi.errors import RateLimitExceeded
from starlette.responses import JSONResponse

from app.core.config import settings
from app.core.degradation import record_degradation

logger = logging.getLogger(__name__)


@functools.cache
def _redis_reachable() -> bool:
    """Probe Redis once, on first call, for the startup log line only.

    Never called at import: it is network I/O (a ~3 s timeout when Redis is down) and the app
    calls it from its startup. The first answer is cached. The result deliberately does
    **not** decide the limiter's storage — see ``_create_limiter``. ``limits`` builds its Redis
    storage lazily (``redis.from_url`` opens no connection) and slowapi probes the backend
    itself on first use, so the limiter needs no import-time check.

    Returns:
        True if Redis answered a PING.
    """
    try:
        client = redis.from_url(settings.REDIS_URL, socket_timeout=2)
        client.ping()
        logger.info("Rate limiter using Redis backend: %s", settings.REDIS_HOST)
        return True
    except (redis.RedisError, OSError, ValueError) as e:
        logger.warning(
            "Redis unreachable at rate-limiter startup; limiting will run per-process "
            "until it recovers: %s",
            str(e),
            exc_info=True,
        )
        return False


def log_redis_reachability() -> bool:
    """Run (once) the Redis probe that logs whether the limiter starts shared or degraded."""
    return _redis_reachable()


def _get_key_func() -> Callable[[Request], str]:
    """Get the key function for rate limiting.

    Uses the client's IP address as the rate limit key.
    Only trusts X-Forwarded-For header from configured trusted proxies.

    Returns:
        A callable that extracts the client identifier from a request.
    """

    def key_func(request: Request) -> str:
        # Shared with the audit log and login records so all three bucket a request the
        # same way. Note this walks the forwarded chain right-to-left; taking the FIRST
        # X-Forwarded-For entry (as this did) lets a client prepend its own value and
        # pick its own rate-limit bucket when more than one proxy is in front of the
        # app (issue #284 A0.5).
        from app.utils.client_ip import resolve_client_ip

        # slowapi flips this flag when the shared store is unreachable and again when
        # it recovers. Reading it here (a bool, on the one function that runs for every
        # rate-limited request) is what makes the degraded window visible in Prometheus
        # instead of only in a log line nobody alerts on.
        if getattr(limiter, "_storage_dead", False):
            record_degradation("rate_limit", "local")

        return resolve_client_ip(request)

    return key_func


def user_or_ip_key(request: Request) -> str:
    """Rate-limit key: the authenticated user's id, falling back to client IP.

    Used for handlers where a per-IP bucket is meaningless — a router with no
    admin gate, behind nginx, where every request currently shares one IP-derived
    bucket per proxy hop until ``RATE_LIMIT_TRUSTED_PROXIES`` is configured (issue
    #668). Keying on the user id sidesteps that: it is set by
    ``get_current_active_user`` onto ``request.state.user_id`` while resolving the
    endpoint's own ``current_user`` dependency, which FastAPI runs *before* calling
    the ``@limiter.limit``-wrapped endpoint function, so it is already present by
    the time this key func runs. Falls back to the shared IP resolver for any
    request that never resolved a user (should not happen on an authenticated
    route, but a key func must never raise).

    Args:
        request: The current request.

    Returns:
        ``f"user:{id}"`` when a user id is known, else the resolved client IP.
    """
    user_id = getattr(request.state, "user_id", None)
    if user_id is not None:
        return f"user:{user_id}"

    from app.utils.client_ip import resolve_client_ip

    return resolve_client_ip(request)


def login_rate_key(request: Request) -> str:
    """Rate-limit key for password sign-in: the client IP AND the submitted username.

    Keyed per IP alone, every user behind one NAT or office proxy shared one bucket, so
    a handful of colleagues signing in at once locked each other out. Keyed per
    ``(ip, username)``, guessing one account's password from one address is limited
    exactly as before, and the per-account lockout (``auth/lockout.py``) still caps it
    across addresses; spraying many usernames from one address is bounded by the looser
    per-IP backstop :func:`get_login_ip_rate_limit` stacked on the same route.

    The username is set on ``request.state.login_username`` (already normalized with
    ``lockout.canonical_identifier``) by the login route's form dependency, which FastAPI
    resolves before the limited endpoint runs, and is hashed here so no address reaches
    the limiter's storage keys.
    """
    client_ip = _client_ip_key(request)
    username = getattr(request.state, "login_username", None)
    if not username:
        return client_ip
    digest = hashlib.sha256(username.encode("utf-8")).hexdigest()[:32]
    return f"login:{client_ip}:{digest}"


def refresh_rate_key(request: Request) -> str:
    """Rate-limit key for token refresh: the presented token's subject, else the client IP.

    ``request.state.refresh_subject`` is set by the refresh route's body dependency only
    when the presented refresh token's signature verifies, so a forged token cannot
    pick (or exhaust) another user's bucket; anything unverifiable stays on the IP.
    """
    subject = getattr(request.state, "refresh_subject", None)
    if subject:
        return f"refresh:{subject}"
    return _client_ip_key(request)


def demo_default_limits() -> list[str]:
    """Every-route per-client-IP ceiling on the public demo (#628); none elsewhere.

    slowapi applies default limits to undecorated routes only through its middleware, which
    ``app/main.py`` installs on the demo alone. Decorated routes keep their own limits.
    """
    if not settings.DEMO_MODE:
        return []
    return [f"{settings.DEMO_RATE_LIMIT_PER_MINUTE}/minute"]


def _with_request_timeouts(redis_url: str) -> str:
    """``redis_url`` with the request socket timeouts as query options.

    slowapi checks limits synchronously, on the event loop for an async route, so an
    unbounded read on a hung Redis would stall every request in the process. A timeout
    raises, and the in-memory fallback takes over. redis-py parses ``socket_timeout`` and
    ``socket_connect_timeout`` from the URL query as floats; ``Limiter(storage_options=)``
    is typed ``dict[str, str]``, which cannot carry them.
    """
    parts = urlsplit(redis_url)
    query = dict(parse_qsl(parts.query))
    query["socket_timeout"] = str(settings.REDIS_REQUEST_SOCKET_TIMEOUT_SECONDS)
    query["socket_connect_timeout"] = str(settings.REDIS_REQUEST_CONNECT_TIMEOUT_SECONDS)
    return urlunsplit(parts._replace(query=urlencode(query)))


def _new_limiter(storage_uri: str | None) -> Limiter:
    """The app's limiter over ``storage_uri`` (``None``: per-process memory)."""
    return Limiter(
        key_func=_client_ip_key,
        enabled=settings.RATE_LIMIT_ENABLED,
        # Empty outside the public demo: limits are per-endpoint (see demo_default_limits).
        default_limits=[*demo_default_limits()],
        headers_enabled=True,  # Add rate limit headers to responses
        strategy="fixed-window",  # Simple fixed window strategy
        storage_uri=storage_uri,
        # Without this, a dead storage raises out of the limiter instead of degrading;
        # with it and an empty fallback list, slowapi re-evaluates the route's OWN
        # limits against in-memory storage, so limits stay enforced while degraded.
        in_memory_fallback_enabled=True,
    )


def _create_limiter() -> Limiter:
    """Create and configure the rate limiter instance.

    The limiter is **always** pointed at Redis, and slowapi's own in-memory fallback
    is enabled so a Redis outage degrades to per-process counting and then recovers.

    This used to probe Redis once, at import, and pass ``storage_uri=None`` — i.e.
    ``memory://`` — if that single probe failed. Because the module-level ``limiter``
    is bound into every ``@limiter.limit(...)`` decorator at import time, that choice
    was permanent for the process lifetime: a Redis blip during startup left the whole
    replica counting requests in its own memory forever, so N replicas behind a load
    balancer meant N x the configured auth rate limit and no shared throttle at all.

    With a real ``storage_uri``, slowapi marks the storage dead on the first failed
    operation, serves the same route limits from ``MemoryStorage``, and re-checks the
    backend on an exponential backoff (``Limiter.__should_check_backend``), clearing
    the flag as soon as Redis answers. That is the library's own re-probe — preferred
    over bolting a second one onto its internals.

    Returns:
        Configured Limiter instance.
    """
    try:
        # Building the storage does NOT connect (limits is lazy), so an unreachable
        # Redis lands here happily and degrades at first use. This only catches a
        # genuinely unusable URI or a missing redis client library.
        limiter = _new_limiter(_with_request_timeouts(settings.REDIS_URL))
    except (ConfigurationError, ValueError, ImportError) as e:
        logger.error(
            "Cannot build a Redis-backed rate limiter (%s); falling back to per-process "
            "counting. Rate limits will NOT be shared across replicas.",
            e,
            exc_info=True,
        )
        record_degradation("rate_limit", "local")
        limiter = _new_limiter(None)

    if not settings.RATE_LIMIT_ENABLED:
        logger.info("Rate limiting is DISABLED via configuration")

    return limiter


# The plain per-client-IP key, with the degraded-storage metric; the default key func.
_client_ip_key = _get_key_func()

# Global limiter instance
limiter = _create_limiter()


#: Per-process stand-in while the shared storage is unreachable, so a per-token limit stays
#: enforced (per replica) instead of failing open. Same strategy as the app limiter.
_keyed_fallback = FixedWindowRateLimiter(MemoryStorage())


def hit_keyed_limit(namespace: str, key: str, per_minute: int) -> int | None:
    """Count one hit of ``key`` against ``per_minute`` in ``namespace``; seconds to wait if over.

    For limits keyed by something other than the client address (issue #1393: one service
    token, or the refusal-audit throttle of one token). It drives the app limiter's own
    strategy over the shared Redis storage (slowapi's public ``Limiter.limiter``, which is
    already the in-memory fallback while slowapi has marked the storage dead), so there is no
    second store. A storage error on this call degrades to per-process counting and is counted
    like every other degraded security control.

    The on/off switch is the app limiter's own ``enabled`` (built from
    ``RATE_LIMIT_ENABLED``), so a keyed limit is on exactly when the route limits are.

    Returns:
        ``None`` when the hit is within the limit (or limiting is disabled), else the whole
        seconds until the window resets (at least 1), for ``Retry-After``.
    """
    if not limiter.enabled:
        return None
    item = RateLimitItemPerMinute(per_minute)
    strategy: RateLimiter = limiter.limiter
    try:
        allowed = strategy.hit(item, namespace, key)
    except (redis.exceptions.RedisError, StorageError):
        logger.warning("Rate limit storage unreachable for %s; counting per process", namespace)
        record_degradation("rate_limit", "local")
        strategy = _keyed_fallback
        allowed = strategy.hit(item, namespace, key)
    if allowed:
        return None
    try:
        reset_time = strategy.get_window_stats(item, namespace, key).reset_time
    except (redis.exceptions.RedisError, StorageError):
        return 60
    return max(1, math.ceil(reset_time - time.time()))


def get_auth_rate_limit() -> str:
    """Get the rate limit string for authentication endpoints.

    Returns:
        Rate limit string in slowapi format (e.g., "10/minute").
    """
    return f"{settings.RATE_LIMIT_AUTH_PER_MINUTE}/minute"


def get_login_ip_rate_limit() -> str:
    """Per-client-IP backstop on password sign-in, above the per-(IP, username) limit.

    ``LOGIN_IP_BACKSTOP_MULTIPLIER`` x ``RATE_LIMIT_AUTH_PER_MINUTE``: room for many people
    behind one address, while one address still cannot try unlimited usernames.

    Returns:
        Rate limit string in slowapi format (e.g., "100/minute").
    """
    from app.core.constants.auth import LOGIN_IP_BACKSTOP_MULTIPLIER

    return f"{settings.RATE_LIMIT_AUTH_PER_MINUTE * LOGIN_IP_BACKSTOP_MULTIPLIER}/minute"


def get_auth_methods_rate_limit() -> str:
    """Rate limit string for ``GET /auth/methods`` (issue #1131).

    Separate from :func:`get_auth_rate_limit`: that one guards credential guessing, but
    this endpoint is public, read-only and hit on every SPA page load.

    Returns:
        Rate limit string in slowapi format (e.g., "60/minute").
    """
    return f"{settings.RATE_LIMIT_AUTH_METHODS_PER_MINUTE}/minute"


def get_api_rate_limit() -> str:
    """Get the rate limit string for general API endpoints.

    Returns:
        Rate limit string in slowapi format (e.g., "100/minute").
    """
    return f"{settings.RATE_LIMIT_API_PER_MINUTE}/minute"


def get_llm_outbound_rate_limit() -> str:
    """Rate limit string for handlers that fetch a caller-supplied LLM ``base_url``.

    Covers ``POST /llm-settings/test`` and the ``GET .../models`` discovery
    handlers (issue #676) — deliberately tighter than :func:`get_api_rate_limit`,
    see the ``RATE_LIMIT_LLM_OUTBOUND_PER_MINUTE`` docstring in ``core/config.py``.

    Returns:
        Rate limit string in slowapi format (e.g., "10/minute").
    """
    return f"{settings.RATE_LIMIT_LLM_OUTBOUND_PER_MINUTE}/minute"


def get_directory_rate_limit() -> str:
    """Rate limit string for ``GET /users/search`` (issue #904).

    The sharing / group-member-add autocomplete.

    See the ``RATE_LIMIT_DIRECTORY_PER_MINUTE`` docstring in ``core/config.py`` for the
    derivation. This is a volume/noise bound, not an enumeration proof — the query
    minimum length and tenant gate already applied to this route are what limit what a
    single request can see.

    Returns:
        Rate limit string in slowapi format (e.g., "60/minute").
    """
    return f"{settings.RATE_LIMIT_DIRECTORY_PER_MINUTE}/minute"


def get_search_rate_limit() -> str:
    """Rate limit string for ``GET /search`` (the hybrid transcript+summary search, issue #904).

    Not :func:`get_api_rate_limit` (100/minute, meant for cheap CRUD reads) —
    this route can burn ~2s of Presidio snippet masking per call, the same
    argument ``RATE_LIMIT_LLM_OUTBOUND_PER_MINUTE`` already makes. See the
    ``RATE_LIMIT_SEARCH_PER_MINUTE`` docstring in ``core/config.py`` for the
    derivation. Deliberately does NOT cover ``GET /search/count`` or
    ``GET /search/suggestions`` — see ``search_transcripts``'s own docstring
    for why those stay unlimited.

    Returns:
        Rate limit string in slowapi format (e.g., "30/minute").
    """
    return f"{settings.RATE_LIMIT_SEARCH_PER_MINUTE}/minute"


def rate_limit_exceeded_handler(request: Request, exc: Exception) -> Response:
    """Exception handler for rate limit exceeded errors.

    Logs the rate-limited request and returns a 429 Too Many Requests response.

    Args:
        request: The FastAPI request object.
        exc: The RateLimitExceeded exception.

    Returns:
        JSONResponse with 429 status code and error details.
    """
    if not isinstance(exc, RateLimitExceeded):
        raise exc
    # Same resolver as key_func, so the logged address matches the bucketed one.
    from app.utils.client_ip import resolve_client_ip

    client_ip = resolve_client_ip(request)

    # Log the rate-limited request
    logger.warning(
        "Rate limit exceeded: IP=%s, path=%s, method=%s, limit=%s",
        client_ip,
        request.url.path,
        request.method,
        exc.detail,
    )

    # Return a structured error response
    retry_seconds = _retry_after_from_window_stats(request, exc)
    if retry_seconds is None:
        # Fallback only: the configured window LENGTH, not time-to-reset. See
        # that function's docstring for why this is a worse number and only
        # reached if slowapi's own per-request state is unexpectedly absent.
        retry_seconds = _extract_retry_seconds(exc.detail)

    return JSONResponse(
        status_code=429,
        content={
            "detail": "Too many requests. Please try again later.",
            "retry_after": exc.detail,
        },
        headers={
            "Retry-After": str(retry_seconds),
            "X-RateLimit-Limit": exc.detail,
        },
    )


def _retry_after_from_window_stats(request: Request, exc: RateLimitExceeded) -> int | None:
    """Seconds until THIS specific bucket resets, read from the limiter's storage.

    ``Retry-After`` must express time-to-reset for the caller's own bucket, not the
    configured window length — a client that trips a 10/minute limit at second 57
    of the window should be told ~3 seconds, not 60. ``_extract_retry_seconds``
    (the previous and now-fallback-only implementation) string-matched the window
    *unit* out of the limit's description and returned a fixed constant per unit —
    always 60 for any "N per minute" limit, regardless of when in the window the
    request landed. That is wrong in both directions: it can tell a caller "60"
    when the true answer is 3 (trains users to give up), or "1" for a "per second"
    limit whose window is actually longer.

    slowapi's own ``__evaluate_limits`` sets ``request.state.view_rate_limit`` to
    ``(limit_item, [limit_key, limit_scope])`` immediately before raising
    ``RateLimitExceeded`` — exactly the ``(item, *identifiers)`` pair
    ``limiter.limiter.get_window_stats`` needs to look up the SAME bucket that was
    just hit, from the same storage (Redis or the in-memory fallback) already
    driving the rest of rate limiting.

    Args:
        request: The current request, carrying slowapi's per-request state.
        exc: The RateLimitExceeded exception being handled.

    Returns:
        Seconds to wait, floored at 1, or ``None`` if the state slowapi normally
        sets is unexpectedly absent or the storage lookup fails — should not
        happen in practice, since ``__evaluate_limits`` always sets it before
        raising.
    """
    view_rate_limit = getattr(request.state, "view_rate_limit", None)
    if not view_rate_limit:
        return None

    limit_item, identifiers = view_rate_limit
    try:
        reset_at, _remaining = limiter.limiter.get_window_stats(limit_item, *identifiers)
        return max(1, int(reset_at - time.time()))
    except Exception:
        # The 429 is still answered (from the configured window), but a dead limiter store is
        # an outage: count it where the other degraded-store paths are counted.
        logger.warning("Could not query rate limit window stats", exc_info=True)
        record_degradation("rate_limit", "local")
        return None


def _extract_retry_seconds(limit_detail: str) -> int:
    """Fallback ONLY: the window length parsed from the limit string.

    See ``_retry_after_from_window_stats``, which is preferred whenever slowapi's per-request
    state is available. This returns the configured window LENGTH parsed out of the limit
    description string, not time until this specific bucket resets, and is wrong for any
    request that doesn't land at the very start of a fresh window.

    Args:
        limit_detail: Rate limit detail string (e.g., "10 per 1 minute").

    Returns:
        Number of seconds in the limit's configured window.
    """
    # Default retry time based on limit window
    if "minute" in limit_detail.lower():
        return 60
    if "hour" in limit_detail.lower():
        return 3600
    if "second" in limit_detail.lower():
        return 1
    if "day" in limit_detail.lower():
        return 86400
    return 60  # Default to 1 minute

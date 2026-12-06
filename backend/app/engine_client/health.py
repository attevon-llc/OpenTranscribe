"""HTTP health probes of the engine (``/healthz``, ``/readyz``) for the admin and settings panels.

The engine answers ``/healthz`` with its identity (``engine = "ot-engine"``, profile, config
hash, contract version) and ``/readyz`` with 200 only once its models are verified. These
probes answer display questions ("is the engine there, is it ready, what is it running");
routing never reads them (``services/engine_switch`` decides from the deployment, and a job
that cannot run fails with the engine's own typed error).

The URL is ``DIAR_NATIVE_URL``, the name the engine's compat HTTP listener kept.
"""

from __future__ import annotations

import http.client
import json
import logging
import threading
import time
import urllib.error
import urllib.request
from typing import TYPE_CHECKING
from typing import Any

from app.core.env import env_float
from app.core.env import env_str
from app.engine_client.http_auth import engine_auth_headers

if TYPE_CHECKING:
    from collections.abc import Callable

logger = logging.getLogger(__name__)

_DEFAULT_URL = env_str("DIAR_NATIVE_URL", "http://diar-native:8701")

#: What the engine puts in `/healthz` as `engine`.
ENGINE_ID = "ot-engine"

# Probe TTL cache. A bare live GET costs the full connect timeout whenever the engine is
# unreachable, and a settings or stats read may probe several times.
#
# ⚠️ The TTL MUST exceed the probe timeout, which is why the floor below is not advisory. An
# unreachable engine's probe takes the whole timeout, so an entry stamped after it is already
# that old; with a TTL shorter than the probe, every entry is born expired and the cache serves
# nothing.
_PROBE_TIMEOUT_S = 5.0

#: urllib raises OSError subclasses (URLError, timeouts); a torn response raises HTTPException.
_PROBE_ERRORS = (OSError, http.client.HTTPException)
_READY_CACHE_TTL_S_CONFIGURED = env_float("DIAR_NATIVE_READY_CACHE_TTL_S", 8.0)
_READY_CACHE_TTL_S = max(_READY_CACHE_TTL_S_CONFIGURED, _PROBE_TIMEOUT_S + 1.0)
if _READY_CACHE_TTL_S != _READY_CACHE_TTL_S_CONFIGURED:
    logger.warning(
        "DIAR_NATIVE_READY_CACHE_TTL_S=%s is below the probe-timeout floor; using %ss instead "
        "(a shorter TTL makes the readiness cache a no-op, see the comment above)",
        _READY_CACHE_TTL_S_CONFIGURED,
        _READY_CACHE_TTL_S,
    )
#: Keyed by (endpoint, url) so readiness and liveness cache independently.
_ready_cache: dict[tuple[str, str], tuple[float, bool]] = {}
_ready_cache_lock = threading.Lock()

#: /healthz BODIES, cached on the same window as the boolean probes above.
_status_cache: dict[str, tuple[float, dict]] = {}


def _cached_probe(kind: str, url: str, probe: Callable[[str], bool]) -> bool:
    """Run *probe* for (kind, url), reusing a result younger than the TTL."""
    key = (kind, url)
    with _ready_cache_lock:
        cached = _ready_cache.get(key)
        if cached is not None and time.monotonic() - cached[0] < _READY_CACHE_TTL_S:
            return cached[1]

    result = probe(url)

    # Stamp AFTER the probe, never before — see the timeout note above.
    with _ready_cache_lock:
        _ready_cache[key] = (time.monotonic(), result)
    return result


def _open(url: str, timeout: float) -> http.client.HTTPResponse:
    """``urlopen`` of a GET that carries the engine's internal secret when one is configured."""
    request = urllib.request.Request(  # noqa: S310 - internal service
        url, headers=engine_auth_headers()
    )
    response: http.client.HTTPResponse = urllib.request.urlopen(request, timeout=timeout)  # noqa: S310 - internal service  # nosec B310
    return response


def engine_live(base_url: str | None = None) -> bool:
    """True when the engine answers ``/healthz`` (liveness, NOT readiness: see :func:`engine_ready`)."""
    return _cached_probe("healthz", (base_url or _DEFAULT_URL).rstrip("/"), _live_uncached)


def _live_uncached(url: str) -> bool:
    try:
        with _open(f"{url}/healthz", _PROBE_TIMEOUT_S) as resp:
            return bool(resp.status == 200)
    except _PROBE_ERRORS:  # unreachable for any reason means "not live"
        logger.debug("engine /healthz probe failed", exc_info=True)
        return False


def engine_health(base_url: str | None = None) -> dict:
    """The engine's ``/healthz`` body, or ``{}`` if it cannot be read (TTL-cached)."""
    url = (base_url or _DEFAULT_URL).rstrip("/")
    with _ready_cache_lock:
        hit = _status_cache.get(url)
        if hit is not None and time.monotonic() - hit[0] < _READY_CACHE_TTL_S:
            return hit[1]
    try:
        with _open(f"{url}/healthz", _PROBE_TIMEOUT_S) as resp:
            body = json.loads(resp.read())
            result = body if isinstance(body, dict) else {}
    except (*_PROBE_ERRORS, ValueError):  # a missing body must never fail the caller
        logger.debug("engine /healthz body unreadable", exc_info=True)
        result = {}
    with _ready_cache_lock:
        _status_cache[url] = (time.monotonic(), result)
    return result


def engine_backend_active(base_url: str | None = None) -> bool:
    """True when the target behind the URL is the engine (``/healthz`` names ``ot-engine``)."""
    return engine_health(base_url).get("engine") == ENGINE_ID


def engine_status(base_url: str | None = None) -> dict[str, Any] | None:
    """Identity and ``Admin.Capacity`` of the engine behind the URL, or ``None`` when absent.

    ``profile``, ``config_sha256``, ``engine_version`` and ``contract_version`` come from
    ``/healthz``; ``capacity`` is :func:`app.engine_client.admin_status.engine_capacity`, which
    runs ``check_capacity`` and reports a contract mismatch as a reason, not an exception.
    """
    url = (base_url or _DEFAULT_URL).rstrip("/")
    body = engine_health(url)
    if body.get("engine") != ENGINE_ID:
        return None
    from app.engine_client.admin_status import engine_capacity

    return {
        "engine_version": body.get("engine_version"),
        "profile": body.get("profile"),
        "config_sha256": body.get("config_sha256"),
        "contract_version": body.get("contract_version"),
        "capacity": engine_capacity(url),
    }


def engine_ready(base_url: str | None = None) -> bool:
    """True when the engine can SERVE: ``/readyz`` is 200 only once its models are verified."""
    return _cached_probe("readyz", (base_url or _DEFAULT_URL).rstrip("/"), _ready_uncached)


def _ready_uncached(url: str) -> bool:
    try:
        with _open(f"{url}/readyz", _PROBE_TIMEOUT_S) as resp:
            return bool(resp.status == 200)
    except urllib.error.HTTPError as exc:
        status = engine_health(url)
        logger.warning(
            "engine is up but not ready (HTTP %s, models_state=%s): %s",
            exc.code,
            status.get("models_state", "unknown"),
            status.get("models_reason", "no reason given"),
        )
        return False
    except _PROBE_ERRORS:  # unreachable for any reason means "not ready"
        logger.debug("engine /readyz probe failed", exc_info=True)
        return False


def engine_diagnostics(base_url: str | None = None) -> dict[str, Any]:
    """Live engine diagnostics for the admin stats surface: can it serve RIGHT NOW."""
    url = (base_url or _DEFAULT_URL).rstrip("/")
    live = engine_live(url)
    ready = engine_ready(url)
    status = engine_health(url)
    return {
        "url": url,
        "live": live,
        "ready": ready,
        "models_state": status.get("models_state"),
        "models_reason": status.get("models_reason"),
        "engine": engine_status(url) if live else None,
    }


#: The diarization model the engine serves (speakrs over the community-1 export).
DIARIZATION_MODEL_NAME = "pyannote/speaker-diarization-community-1"


def describe_speaker_detection() -> dict[str, Any]:
    """The admin stats panels' view of this server's speaker detection: the engine, and whether it is ready.

    The engine is the only local detector, so there is no configured-versus-effective split to
    report: ``refusing`` is True exactly when the engine cannot serve, and speaker detection on
    this server fails until it recovers. Costs at most one TTL-cached ``/readyz`` probe.
    """
    ready = engine_ready()
    return {
        "effective": ENGINE_ID,
        "description": (
            "ot-engine (speakrs, community-1)"
            if ready
            else "ot-engine is not ready; speaker detection on this server fails until it recovers"
        ),
        "refusing": not ready,
    }

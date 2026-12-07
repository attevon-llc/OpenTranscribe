"""The internal secret on HTTP calls to the engine (or to the diar-native sidecar behind the same URL).

The deployment mounts the secret as a file (``docker-compose.yml``) and names it in
``OT_ENGINE_INTERNAL_SECRET_FILE``. The engine's compatible routes refuse a call without
``Authorization: Bearer <secret>``; the sidecar ignores the header, so every client adds it the same
way and the same code serves both. The secret is read from the file, never from an environment
variable, and never appears in a log record or an error message.
"""

from __future__ import annotations

import functools
import logging

from app.core.env import env_str

logger = logging.getLogger(__name__)

AUTH_FILE_ENV = "OT_ENGINE_INTERNAL_SECRET_FILE"
#: The engine's HTTP listener, the same host the diar-native sidecar URL names.
HTTP_URL_ENV = "DIAR_NATIVE_URL"
DEFAULT_HTTP_URL = "http://ot-engine:8710"


class EngineSecretError(RuntimeError):
    """The secret file is named but cannot be used. The message never carries its content."""


@functools.lru_cache(maxsize=4)
def _read(path: str) -> str:
    """Read and cache the secret at ``path``; a failure is not cached, so a late file works."""
    try:
        with open(path, encoding="utf-8") as handle:
            secret = handle.read().strip()
    except OSError as exc:
        raise EngineSecretError(
            f"{AUTH_FILE_ENV}={path} cannot be read ({exc.strerror or type(exc).__name__})"
        ) from None
    if not secret:
        raise EngineSecretError(f"{AUTH_FILE_ENV}={path} is empty")
    return secret


def engine_auth_headers() -> dict[str, str]:
    """The ``Authorization`` header for a call to the engine, or ``{}`` when no secret is configured.

    Returns:
        ``{"Authorization": "Bearer <secret>"}`` when ``OT_ENGINE_INTERNAL_SECRET_FILE`` is set,
        otherwise an empty dict (the sidecar needs none).

    Raises:
        EngineSecretError: The variable is set but the file is missing, unreadable or empty. This is
            deliberately loud: a missing secret would otherwise surface as a 401 that reads like
            an engine fault.
    """
    path = env_str(AUTH_FILE_ENV).strip()
    if not path:
        return {}
    return {"Authorization": f"Bearer {_read(path)}"}


def engine_secret() -> str | None:
    """The internal secret itself, for keying the fairness HMAC; ``None`` when none is configured.

    Raises:
        EngineSecretError: As :func:`engine_auth_headers`.
    """
    path = env_str(AUTH_FILE_ENV).strip()
    return _read(path) if path else None


def engine_http_base_url() -> str:
    """Base URL of the engine's HTTP routes (``DIAR_NATIVE_URL``, which names the same host)."""
    return env_str(HTTP_URL_ENV, DEFAULT_HTTP_URL)

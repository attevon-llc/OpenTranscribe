"""SSRF guard for ASR providers that dial a user- or operator-supplied base URL.

Extracted from ``GladiaProvider._resolve_base_url`` (issue #594) so every provider whose
``base_url`` reaches the wire (Gladia, and the OpenAI-compatible provider of #883) shares
one implementation. The mechanics live in :mod:`app.utils.url_validation`
(``is_safe_url`` -> ``socket.getaddrinfo`` + ``ipaddress`` classification of EVERY answer).

Residual risk, shared with ``llm_service``: this validates at construction and the HTTP
client resolves again at connect time (DNS rebinding window). Per-request pinning is the
caller's job where it matters (see ``GladiaProvider._guarded_request``).
"""

from __future__ import annotations

import logging
from urllib.parse import urlsplit

from app.core.exceptions import ASRConfigurationError
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
logger.addFilter(MessageFreeTracebackFilter())


def _log_safe(url: str) -> str:
    """Scheme://host[:port] only: never userinfo, path or query."""
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        port = f":{parts.port}" if parts.port else ""
        return f"{parts.scheme}://{host}{port}"
    except ValueError:
        return "<unparseable>"


def resolve_guarded_base_url(candidate: str, *, provider_label: str, default: str | None) -> str:
    """Return *candidate* normalised, or raise if it is not a permitted outbound target.

    Args:
        candidate: Raw configured base URL (blank allowed only when *default* is given).
        provider_label: Human name used in the error text, e.g. ``"Gladia"``.
        default: The provider's own literal vendor URL. It is exempt from the guard (it is
            code, never user input; guarding it would cost a live DNS lookup on every
            construction). ``None`` means no exempt host: every URL is checked.

    Raises:
        ASRConfigurationError: Blank without a default, not http(s), or refused by
            ``is_safe_url`` (private/loopback/link-local unless
            ``ASR_ALLOW_PRIVATE_ENDPOINTS``; metadata addresses always). The message is
            generic and names the flag; the specific reason is logged server-side.
    """
    cleaned = (candidate or "").strip().rstrip("/")
    if not cleaned:
        if default is not None:
            return default
        raise ASRConfigurationError(f"A base URL is required for {provider_label}.")
    if default is not None and cleaned == default:
        return cleaned

    from app.core.config import settings as _settings
    from app.utils.url_validation import is_safe_url

    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        logger.warning(
            "Refusing %s base_url %s: not an http(s) URL with a host",
            provider_label,
            _log_safe(cleaned),
        )
        raise ASRConfigurationError(
            f"The configured {provider_label} base URL must be an http(s) URL with a host."
        )

    safe, reason = is_safe_url(cleaned, allow_private=_settings.ASR_ALLOW_PRIVATE_ENDPOINTS)
    if not safe:
        logger.warning("Refusing %s base_url %s: %s", provider_label, _log_safe(cleaned), reason)
        raise ASRConfigurationError(
            f"The configured {provider_label} base URL is not a permitted outbound target. It "
            "must be a publicly reachable http(s) address. Set "
            "ASR_ALLOW_PRIVATE_ENDPOINTS=true to allow a self-hosted endpoint on a "
            "private network."
        )
    return cleaned

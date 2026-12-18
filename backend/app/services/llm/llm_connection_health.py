"""Passive health of an LLM connection, learned from real calls (v0.10.0, plan section 7.2).

``user_llm_settings`` held only the result of the explicit "Test connection". This records what
the features actually experience: ``last_used_at`` after a call that worked, and
``last_error_at`` plus ``last_error_code`` after one that did not. Written from ONE seam,
``LLMMeteringMixin._account_call`` (and the stream's settle), so every feature is covered without
per-feature code; the explicit test stays the active check. The pattern is LiteLLM's per
deployment healthy/unhealthy list, kept passively so no tokens are spent on a background probe:
https://docs.litellm.ai/docs/proxy/health

**The code is a class, never text.** Provider error text can echo the prompt, so only a member of
the closed ``LLMErrorCode`` set is stored (the table's CHECK enforces it too).

**Writes are throttled twice.** A process remembers when it last wrote each connection and skips
the database inside ``THROTTLE_SECONDS`` (this is a write throttle, not a read cache: nothing
reads it, and a stale entry only delays a health stamp). The conditional UPDATE in
``llm_config_queries`` is the authority across processes. Recording never raises and never
blocks a feature: a database problem is logged and the call's result stands.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

import httpx
import requests

from app.core.enums import LLMErrorCode
from app.core.exceptions import LLMResponseError
from app.services.llm.llm_config_queries import mark_config_error
from app.services.llm.llm_config_queries import mark_config_used
from app.services.llm.llm_stream import LLMStreamEvent

logger = logging.getLogger(__name__)

#: At most one stamp of each kind per connection per interval (plan section 7.2).
THROTTLE_SECONDS = 60

#: Stream error codes that are ours, not the provider's (``LLMStreamEvent.code``).
_BUDGET_CODES = frozenset({"llm_budget_exceeded", "llm_budget_unavailable"})
_BLOCKED_CODE = "llm_endpoint_blocked"

#: HTTP status to class. Anything else a provider answers is ``provider_error``.
_STATUS_CODES: Mapping[int, LLMErrorCode] = {
    401: LLMErrorCode.AUTH_FAILED,
    403: LLMErrorCode.AUTH_FAILED,
    402: LLMErrorCode.QUOTA_EXCEEDED,
    404: LLMErrorCode.MODEL_NOT_FOUND,
    408: LLMErrorCode.TIMEOUT,
    429: LLMErrorCode.RATE_LIMITED,
    504: LLMErrorCode.TIMEOUT,
}

_OK = "ok"
_last_write: dict[tuple[int, str], float] = {}
_last_write_lock = threading.Lock()
#: Connections per process are few; the bound only stops a pathological id stream.
_MAX_REMEMBERED = 2048


def code_for_status(status: int | None) -> LLMErrorCode:
    """The class of failure for a provider's HTTP status (``None`` is a failure with no status)."""
    if status is None:
        return LLMErrorCode.PROVIDER_ERROR
    return _STATUS_CODES.get(status, LLMErrorCode.PROVIDER_ERROR)


def code_for_exception(exc: BaseException) -> LLMErrorCode:
    """The class of failure a call's exception stands for (never its text)."""
    from app.services.llm.llm_budget import LLMBudgetExceededError
    from app.services.llm.llm_service import LLMEndpointBlockedError

    if isinstance(exc, LLMBudgetExceededError):
        return LLMErrorCode.BUDGET_REFUSED
    if isinstance(exc, LLMEndpointBlockedError):
        return LLMErrorCode.EGRESS_REFUSED
    if isinstance(exc, LLMResponseError) and exc.http_status:
        return code_for_status(exc.http_status)
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, requests.exceptions.Timeout | httpx.TimeoutException | TimeoutError):
            return LLMErrorCode.TIMEOUT
        cause = cause.__cause__
    return LLMErrorCode.PROVIDER_ERROR


def code_for_stream_error(event: LLMStreamEvent) -> LLMErrorCode:
    """The class of failure an ``error`` stream event stands for."""
    if event.code in _BUDGET_CODES:
        return LLMErrorCode.BUDGET_REFUSED
    if event.code == _BLOCKED_CODE:
        return LLMErrorCode.EGRESS_REFUSED
    if event.timed_out:
        return LLMErrorCode.TIMEOUT
    return code_for_status(event.http_status)


def _due(config_id: int, kind: str) -> bool:
    """Whether this process may write ``kind`` for the connection now (and remember that it did)."""
    now = time.monotonic()
    with _last_write_lock:
        last = _last_write.get((config_id, kind))
        if last is not None and now - last < THROTTLE_SECONDS:
            return False
        if len(_last_write) >= _MAX_REMEMBERED:
            _last_write.clear()
        _last_write[(config_id, kind)] = now
        if kind != _OK:
            # A success after a failure must be recorded at once, so the card turns healthy.
            _last_write.pop((config_id, _OK), None)
    return True


def record_outcome(config_id: int | None, error: LLMErrorCode | None = None) -> None:
    """Record that a feature call through the stored connection ``config_id`` ended.

    ``error=None`` is a success. ``config_id=None`` (the system provider, which has no row) is
    ignored. Never raises: health is bookkeeping and must not fail the call it describes.
    """
    if config_id is None or not _due(config_id, _OK if error is None else error.value):
        return
    try:
        from app.db.session_utils import session_scope

        with session_scope() as db:
            if error is None:
                mark_config_used(db, config_id, min_interval_s=THROTTLE_SECONDS)
            else:
                mark_config_error(db, config_id, error.value, min_interval_s=THROTTLE_SECONDS)
    except Exception:  # bookkeeping never fails the feature
        logger.warning("Could not record the health of LLM connection %s", config_id, exc_info=True)


@dataclass(frozen=True)
class ConnectionHealth:
    """What the connection card shows: a state and the two timestamps behind it."""

    state: str
    last_used_at: datetime | None
    last_error_at: datetime | None
    last_error_code: str | None


STATE_NEVER_USED = "never_used"
STATE_HEALTHY = "healthy"
STATE_ERROR = "error"


def health_of(
    last_used_at: datetime | None, last_error_at: datetime | None, last_error_code: str | None
) -> ConnectionHealth:
    """Derive the card state: ``error`` while the newest signal is a failure, else ``healthy``."""
    if last_error_at is not None and (last_used_at is None or last_error_at >= last_used_at):
        state = STATE_ERROR
    elif last_used_at is not None:
        state = STATE_HEALTHY
    else:
        state = STATE_NEVER_USED
    return ConnectionHealth(state, last_used_at, last_error_at, last_error_code)

"""Name the class of failure behind a "Test connection" result (``LLMTestReason``).

The test returns an English sentence for logs and as a fallback, and a ``reason`` the settings UI
turns into its own localized text. Status and exception classes come from
``llm_connection_health`` (the same classification that records a connection's runtime health),
so the explicit test and the passive health read a 401 or a timeout the same way; this module
only widens it with what only a test can tell (unreachable, endpoint not found).
"""

from __future__ import annotations

import httpx
import requests

from app.core.enums import LLMErrorCode
from app.core.enums import LLMTestReason
from app.core.exceptions import LLMResponseError
from app.services.llm.llm_connection_health import code_for_exception
from app.services.llm.llm_connection_health import code_for_status

_FROM_ERROR_CODE: dict[LLMErrorCode, LLMTestReason] = {
    LLMErrorCode.AUTH_FAILED: LLMTestReason.AUTH_FAILED,
    LLMErrorCode.RATE_LIMITED: LLMTestReason.RATE_LIMITED,
    LLMErrorCode.MODEL_NOT_FOUND: LLMTestReason.MODEL_NOT_FOUND,
    LLMErrorCode.QUOTA_EXCEEDED: LLMTestReason.QUOTA_EXCEEDED,
    LLMErrorCode.TIMEOUT: LLMTestReason.TIMEOUT,
    LLMErrorCode.PROVIDER_ERROR: LLMTestReason.PROVIDER_ERROR,
    # A test never enforces the token budget, so only the egress refusal can occur here.
    LLMErrorCode.BUDGET_REFUSED: LLMTestReason.PROVIDER_ERROR,
    LLMErrorCode.EGRESS_REFUSED: LLMTestReason.ENDPOINT_BLOCKED,
}

_CONNECTION_ERRORS = (requests.exceptions.ConnectionError, httpx.TransportError, ConnectionError)


def reason_for_status(status: int, *, listing: bool = False) -> LLMTestReason:
    """The failure class of an HTTP answer.

    ``listing`` is the models-list probe, where a 404 means the base URL has no such route, not
    that the configured model is missing (the list is not asked about a model).
    """
    if listing and status == 404:
        return LLMTestReason.ENDPOINT_NOT_FOUND
    return _FROM_ERROR_CODE[code_for_status(status)]


def reason_for_exception(exc: BaseException) -> LLMTestReason:
    """The failure class of an exception raised while dialling; ``UNKNOWN`` when it names none."""
    code = code_for_exception(exc)
    if code is not LLMErrorCode.PROVIDER_ERROR:
        return _FROM_ERROR_CODE[code]
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, _CONNECTION_ERRORS):
            return LLMTestReason.UNREACHABLE
        cause = cause.__cause__
    if isinstance(exc, LLMResponseError):
        return LLMTestReason.PROVIDER_ERROR
    return LLMTestReason.UNKNOWN

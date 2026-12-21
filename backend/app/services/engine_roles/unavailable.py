"""Which failures mean "the engine role is not serving", and the fixed sentence for each.

Only these failures enter the waiting path; any other failure keeps its task's own handling
(a bad response, a database error, an unusable input). The reason is a bounded code with a
FIXED English sentence (the no-raw-echo contract, ``services/CLAUDE.md``): the engine's own text
can quote a path and never reaches a client. The SPA translates by the code
(``engineRoles.reasons.<code>``).
"""

from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Final

from app.services.engine_roles.roles import EngineRole


class UnavailableReason(enum.StrEnum):
    """Why a role could not serve, as far as the caller can tell."""

    NOT_READY = "not_ready"  # 503 / UNAVAILABLE: loading, failed to load, draining
    BUSY = "busy"  # 429 / RESOURCE_EXHAUSTED
    UNREACHABLE = "unreachable"  # connection refused / reset, 502 / 504
    TIMEOUT = "timeout"
    NOT_SERVED = "not_served"  # the engine does not serve the role or its model


REASON_SENTENCES: Final[dict[UnavailableReason, str]] = {
    UnavailableReason.NOT_READY: "the engine has not loaded it yet",
    UnavailableReason.BUSY: "the engine is busy",
    UnavailableReason.UNREACHABLE: "the engine cannot be reached",
    UnavailableReason.TIMEOUT: "the engine did not answer in time",
    UnavailableReason.NOT_SERVED: "the engine does not serve it",
}

#: ``EmbeddingProviderError.reason`` -> what it says about the role.
_EMBEDDING_REASONS: Final[dict[str, UnavailableReason]] = {
    "http_503": UnavailableReason.NOT_READY,
    "http_429": UnavailableReason.BUSY,
    "http_502": UnavailableReason.UNREACHABLE,
    "http_504": UnavailableReason.UNREACHABLE,
    "connection": UnavailableReason.UNREACHABLE,
    "timeout": UnavailableReason.TIMEOUT,
    "model_not_served": UnavailableReason.NOT_SERVED,
    # ``parity_state.PARITY_PENDING_REASON``: the engine has not answered the startup parity
    # check yet, so a chunk write waits for it instead of indexing without vectors.
    "parity_pending": UnavailableReason.NOT_READY,
}

#: gRPC status name of an ``EngineError`` -> what it says about the role.
_ENGINE_STATUSES: Final[dict[str, UnavailableReason]] = {
    "UNAVAILABLE": UnavailableReason.NOT_READY,
    "RESOURCE_EXHAUSTED": UnavailableReason.BUSY,
    "DEADLINE_EXCEEDED": UnavailableReason.TIMEOUT,
}


@dataclass(frozen=True)
class RoleUnavailable:
    """A role that could not serve a call.

    Attributes:
        role: The role the call needed.
        reason: Why, as a bounded code.
        retry_after_s: The engine's ``Retry-After``, when it named one.
    """

    role: EngineRole
    reason: UnavailableReason
    retry_after_s: float | None = None


def role_unavailable(exc: BaseException, role: EngineRole) -> RoleUnavailable | None:
    """The unavailability ``exc`` reports for a call that needed ``role``, or None.

    Args:
        exc: The failure of the call.
        role: The role the call was made for (the caller knows it; the exception may not).

    Returns:
        ``RoleUnavailable`` when the failure says the role cannot serve right now, None for any
        other failure.
    """
    from app.engine_client.errors import EngineError
    from app.engine_client.text import TextUnavailableError
    from app.services.embeddings.types import EmbeddingProviderError

    if isinstance(exc, EmbeddingProviderError):
        reason = _EMBEDDING_REASONS.get(exc.reason)
        return None if reason is None else RoleUnavailable(role, reason, exc.retry_after_s)
    if isinstance(exc, TextUnavailableError):
        return RoleUnavailable(role, UnavailableReason.NOT_SERVED, None)
    if isinstance(exc, EngineError):
        reason = _ENGINE_STATUSES.get(exc.status)
        return None if reason is None else RoleUnavailable(role, reason, exc.retry_after_s)
    if isinstance(exc, (ConnectionError, TimeoutError)):
        return RoleUnavailable(role, UnavailableReason.UNREACHABLE, None)
    return None

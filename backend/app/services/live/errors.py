"""The refusals of the live session service, each with the HTTP status a handler maps it to.

The service layer has no FastAPI import, so a refusal is a typed exception carrying a stable
``code``; ``api/endpoints/live.py`` turns it into a coded error response.
"""

from __future__ import annotations


class LiveSessionError(Exception):
    """A live session request was refused.

    Attributes:
        status_code: The HTTP status the API answers.
        code: A stable machine-readable reason.
        retry_after_s: Seconds for a ``Retry-After`` header, when the refusal is temporary.
    """

    status_code = 400
    code = "live_session_error"

    def __init__(self, message: str, *, retry_after_s: int | None = None) -> None:
        """Record the message and an optional retry delay."""
        super().__init__(message)
        self.retry_after_s = retry_after_s


class LiveDisabledError(LiveSessionError):
    """``live.enabled`` is off."""

    status_code = 403
    code = "live_disabled"


class SessionCapError(LiveSessionError):
    """The user already has as many unfinished sessions as ``live.max_sessions_per_user``."""

    status_code = 409
    code = "live_session_cap"


class NoFreeSlotError(LiveSessionError):
    """No engine has a free live slot (or none can be asked)."""

    status_code = 503
    code = "live_no_free_slot"


class EngineNotOfferedError(LiveSessionError):
    """The requested engine is not installed, not licensed or not allowed here."""

    status_code = 422
    code = "live_engine_not_offered"


class SessionNotFoundError(LiveSessionError):
    """No such session in the caller's scope (a stranger's session is a 404, never a 403)."""

    status_code = 404
    code = "live_session_not_found"


class SessionStateError(LiveSessionError):
    """The session is not in a state that allows the request."""

    status_code = 409
    code = "live_session_state"

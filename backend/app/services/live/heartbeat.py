"""The engine's heartbeat of an open live session (plan section 3.5).

The API is the authority on whether a session is alive; the engine asks every 10 s. The answer is
"carry on" (the call returns) or a refusal, after which the engine ends the session ``revoked``.
A refusal also moves the row to ``ending`` here, so a second heartbeat of the same session
cannot revive it and the sweeper sees the reason.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from typing import TYPE_CHECKING

import app.core.constants.live as live_constants
from app.services.live import session_queries as q
from app.services.system.system_settings_service import get_setting_bool

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.services.live.tokens import LiveTokenClaims

#: How far past the token's ``max_s`` a heartbeat may report before the API ends the session. The
#: engine ends a session at ``max_s`` itself; this is the backstop for an engine that does not.
MAX_DURATION_GRACE_S = 30.0

REASON_REVOKED = "revoked"
REASON_MAX_DURATION = "max_duration"


def record_heartbeat(
    db: Session, claims: LiveTokenClaims, duration_s: float, now: datetime | None = None
) -> str | None:
    """Touch the session, opening it on the first heartbeat.

    The caller commits.

    Args:
        db: A session for the writes.
        claims: The verified token of the session (``verify_live_token_for_control``).
        duration_s: Session length so far, as the engine counts it.
        now: The clock; the current time when omitted.

    Returns:
        ``None`` when the session goes on, else the reason it may not: live transcription was
        turned off, the session ran past its maximum length, or it is no longer ``minted`` or
        ``open``.
    """
    session_uuid = uuid_pkg.UUID(claims.sid)
    if not get_setting_bool(
        db, live_constants.LIVE_ENABLED_KEY, live_constants.DEFAULT_LIVE_ENABLED
    ):
        q.mark_ending(db, session_uuid, REASON_REVOKED)
        return REASON_REVOKED
    if duration_s > claims.max_s + MAX_DURATION_GRACE_S:
        q.mark_ending(db, session_uuid, REASON_MAX_DURATION)
        return REASON_MAX_DURATION
    if not q.mark_open(db, session_uuid, now or datetime.now(UTC)):
        return REASON_REVOKED
    return None

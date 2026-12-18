"""Quarantine-aware WebSocket publish for a file-scoped event (issue #908).

The raw publisher, ``utils.websocket_notify.send_ws_event``, knows nothing about takedown
quarantine; this wrapper asks ``file_availability`` first. It lives in ``services`` because
that check reads the database, which ``utils`` must not reach.
"""

import logging
import uuid as uuid_pkg
from collections.abc import Sequence

from sqlalchemy.orm import Session

from app.services.files import file_availability
from app.utils import websocket_notify

logger = logging.getLogger(__name__)


def send_ws_event_for_file(
    user_id: int,
    notification_type: str,
    data: dict,
    *,
    file_id: int | None = None,
    file_uuid: str | uuid_pkg.UUID | None = None,
    file_uuids: Sequence[str | uuid_pkg.UUID] | None = None,
    db: Session | None = None,
) -> bool:
    """Quarantine-aware twin of :func:`send_ws_event` for a file-scoped event.

    Use this for anything that can identify a ``MediaFile`` — filename, title,
    transcript excerpt, thumbnail, or a speaker label tied to a recording. It
    routes through ``takedown_service``'s suppression predicates before ever
    calling the real :func:`send_ws_event`, so a quarantined file's identity
    cannot reach a non-admin recipient over a live WS push even though the
    same information already 404s on every read surface.

    Exactly ONE of ``file_id``, ``file_uuid``, ``file_uuids`` is required —
    passing zero or more than one raises ``TypeError`` so a file-scoped call
    site with no selector fails LOUD rather than silently degrading into an
    unguarded :func:`send_ws_event` (the entire point of this wrapper).

    ``file_uuids`` mode is for a single event naming MULTIPLE files (e.g. a
    bulk speaker-rename propagation): the caller MUST have already filtered
    the list — and any payload field mirroring it (a ``file_uuids`` array, a
    recomputed count) — through
    ``file_availability.filter_suppressed_file_uuids``. If ANY uuid passed here
    is still suppressed for this recipient, the WHOLE event is dropped rather
    than partially rewritten — there is no way for this function to know
    which payload fields would need to change to remove just the hidden file.

    Args:
        user_id: Internal user ID of the target recipient.
        notification_type: One of the ``NOTIFICATION_TYPE_*`` constants.
        data: Arbitrary payload dict forwarded to the frontend handler.
        file_id: The MediaFile's Postgres integer id, when that's what the
            caller holds.
        file_uuid: The MediaFile's UUID, when that's what the caller holds.
        file_uuids: Multiple MediaFile UUIDs this one event names; see above.
        db: The request's session when an endpoint (or a service it called) sends the event,
            so the availability check reads through it; a Celery task passes none.

    Returns:
        True if published, False if suppressed OR the underlying publish
        failed. The two are deliberately indistinguishable here — a caller
        that needs to tell them apart (e.g. to decide whether to retry)
        should consult ``file_availability.is_notification_suppressed`` (or
        its UUID/batch siblings) itself, rather than retry a suppression.

    Raises:
        TypeError: Zero or more than one of the three selectors was passed.
    """
    selectors_given = sum(x is not None for x in (file_id, file_uuid, file_uuids))
    if selectors_given != 1:
        raise TypeError(
            "send_ws_event_for_file requires exactly one of file_id, file_uuid, "
            f"file_uuids (got {selectors_given}) — a file-scoped WS event must be "
            "able to name a resolved MediaFile"
        )

    if file_id is not None:
        suppressed = file_availability.is_notification_suppressed(file_id, user_id, db)
    elif file_uuid is not None:
        suppressed = file_availability.is_notification_suppressed_for_uuid(file_uuid, user_id, db)
    else:
        assert file_uuids is not None  # narrowed by the selector-count check above
        visible = file_availability.filter_suppressed_file_uuids(file_uuids, user_id, db)
        suppressed = len(visible) != len(list(file_uuids))

    if suppressed:
        # Never log the filename/title/excerpt — only that a send was withheld.
        logger.debug(
            "Suppressing quarantine-gated WS notification for user %s: %s",
            user_id,
            notification_type,
        )
        return False

    return websocket_notify.send_ws_event(user_id, notification_type, data)

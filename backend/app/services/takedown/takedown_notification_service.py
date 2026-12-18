"""Email the owners of taken-down files, once per notice, and log what happened (issue #1254).

The in-app notice is separate and already durable (the owner's takedown history route), so
this is the optional second channel. Rules:

* **Recipients come from the database.** The notify route takes a notice uuid and nothing
  else; an address or a user id supplied by the caller never reaches this module.
* **One email per (notice, owner, event)**, listing every file of theirs that the notice
  covers, however many files a bulk takedown touched. A repeat call sends nothing new.
* **Best effort.** A missing transport or a failed send is recorded and returned as a
  count; it never raises into the takedown, and the reason text is never logged.
* Organization administrators are not notified here. What a platform-recorded notice may
  disclose to them is an authorization decision that has not been made.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from collections import defaultdict
from datetime import UTC
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.enums import TakedownLinkStatus
from app.core.enums import TakedownNotifyEvent
from app.core.enums import TakedownNotifyStatus
from app.core.exceptions import EmailDeliveryError
from app.models.takedown import TakedownNotice
from app.models.takedown import TakedownNoticeFile
from app.models.takedown import TakedownNotification
from app.schemas.takedown_notice import NotifyResponse
from app.services.auth.email_service import email_service
from app.services.takedown.takedown_notice_queries import file_titles
from app.services.takedown.takedown_record_queries import active_recipients
from app.services.takedown.takedown_record_queries import delivery_rows
from app.services.takedown.takedown_record_queries import lock_notice
from app.utils.exception_log_safety import MessageFreeTracebackFilter

logger = logging.getLogger(__name__)
# A mail-transport error names the recipient address: frames only.
logger.addFilter(MessageFreeTracebackFilter())

_IN_FORCE = (
    TakedownLinkStatus.OPEN.value,
    TakedownLinkStatus.COUNTER_NOTICE.value,
    TakedownLinkStatus.UPHELD.value,
)
_CHANNEL = "email"
#: A row in one of these states is final; ``failed`` and ``skipped_no_transport`` are retried.
_FINAL = (TakedownNotifyStatus.SENT.value, TakedownNotifyStatus.SKIPPED_NO_RECIPIENT.value)
#: The response counter each delivery outcome adds one owner to.
_COUNTED = {
    TakedownNotifyStatus.SENT: "sent",
    TakedownNotifyStatus.FAILED: "failed",
    TakedownNotifyStatus.SKIPPED_NO_TRANSPORT: "skipped_no_transport",
}


def _compose(
    event: TakedownNotifyEvent,
    organization: bool,
    items: list[tuple[str, str]],
) -> tuple[str, str, list[str]]:
    """Subject, heading and paragraphs for one owner. ``items`` is ``(title, reason)``."""
    if event is TakedownNotifyEvent.RELEASED:
        lines = [f"- {title}" for title, _ in items]
        return (
            "Access to your files was restored",
            "Your files are accessible again",
            ["The following files were restored:", *lines],
        )
    contact = settings.ABUSE_CONTACT_EMAIL or ""
    if organization:
        dispute = "To dispute this, send a counter-notice to your organization's administrators."
    elif contact:
        dispute = f"To dispute this, email a counter-notice to {contact}."
    else:
        dispute = "To dispute this, contact your service operator with a counter-notice."
    lines = [f"- {title}: {reason}" for title, reason in items]
    return (
        "Files taken down",
        "Some of your files were taken down",
        ["The following files were taken down, with the reason recorded:", *lines, dispute],
    )


def notify_owners(
    db: Session, notice: TakedownNotice, event: TakedownNotifyEvent
) -> NotifyResponse:
    """Email each affected owner once for ``event`` on ``notice``; record every outcome.

    Commits the delivery log per owner so a crash part-way keeps what was already sent.
    Each owner is handled under a row lock on the notice, and the log is re-read under that
    lock: two overlapping calls (a double click, a client retry after a timeout) would
    otherwise both read "not yet sent" and both send.
    """
    wanted = (
        (TakedownLinkStatus.RELEASED.value,) if event is TakedownNotifyEvent.RELEASED else _IN_FORCE
    )
    links = [link for link in notice.files if link.status in wanted]
    counts = {"sent": 0, "failed": 0, "skipped_no_transport": 0, "already_notified": 0}
    if not links:
        return NotifyResponse(**counts)

    by_owner: dict[uuid_pkg.UUID, list[TakedownNoticeFile]] = defaultdict(list)
    for link in links:
        by_owner[link.owner_user_uuid].append(link)
    titles = file_titles(db, (link.file_id for link in links))
    recipients = active_recipients(db, by_owner)
    organization = notice.recorded_by_authority == "organization"
    transport = email_service.has_transport()
    for owner_uuid, group in by_owner.items():
        earned = _notify_owner(
            db,
            notice,
            group,
            event,
            owner_uuid,
            recipients.get(owner_uuid),
            titles,
            transport,
            organization,
        )
        for key, n in earned.items():
            counts[key] += n
    return NotifyResponse(**counts)


def _notify_owner(
    db: Session,
    notice: TakedownNotice,
    group: list[TakedownNoticeFile],
    event: TakedownNotifyEvent,
    owner_uuid: uuid_pkg.UUID,
    recipient: tuple[int, str | None] | None,
    titles: dict[int, str | None],
    transport: bool,
    organization: bool,
) -> dict[str, int]:
    """One owner's email and delivery log, in its own transaction; the counts it earned.

    The notice row lock is released by this owner's commit, so one slow mailbox does not hold
    the whole notice. The log is re-read under that lock, so overlapping calls cannot both send.
    """
    lock_notice(db, notice.id)
    existing = delivery_rows(
        db, [link.id for link in group], event=event.value, channel=_CHANNEL, owner_uuid=owner_uuid
    )
    pending = []
    already = 0
    for link in group:
        row = existing.get(link.id)
        if row is not None and row.status in _FINAL:
            already += 1
        else:
            pending.append(link)
    if not pending:
        db.commit()
        return {"already_notified": already}
    status = _deliver(
        recipient[1] if recipient else None, pending, event, organization, titles, transport
    )
    attempted_at = datetime.now(UTC)
    for link in pending:
        row = existing.get(link.id)
        if row is None:
            row = TakedownNotification(
                link_id=link.id,
                event=event.value,
                recipient_kind="owner",
                recipient_user_uuid=owner_uuid,
                channel=_CHANNEL,
            )
            db.add(row)
        row.recipient_user_id = recipient[0] if recipient else None
        row.status = status.value
        row.attempted_at = attempted_at
    db.commit()
    earned = {"already_notified": already}
    if status in _COUNTED:
        earned[_COUNTED[status]] = 1
    return earned


def _deliver(
    email: str | None,
    group: list[TakedownNoticeFile],
    event: TakedownNotifyEvent,
    organization: bool,
    titles: dict[int, str | None],
    transport: bool,
) -> TakedownNotifyStatus:
    """Send one owner's email and classify the result. Never raises, never logs the text."""
    if not email:
        return TakedownNotifyStatus.SKIPPED_NO_RECIPIENT
    if not transport:
        logger.info("Takedown email not sent: no mail transport is configured")
        return TakedownNotifyStatus.SKIPPED_NO_TRANSPORT
    items = [
        (
            (titles.get(link.file_id) if link.file_id is not None else None) or "A file",
            link.owner_reason,
        )
        for link in group
    ]
    subject, heading, paragraphs = _compose(event, organization, items)
    try:
        email_service.send_takedown_notice(str(email), subject, heading, paragraphs)
    except EmailDeliveryError as exc:  # a failed notice must never break the takedown
        # Class name only, no traceback: the message can quote the recipient address or the legal reason.
        logger.warning("Takedown email failed (%s)", type(exc).__name__)
        return TakedownNotifyStatus.FAILED
    return TakedownNotifyStatus.SENT

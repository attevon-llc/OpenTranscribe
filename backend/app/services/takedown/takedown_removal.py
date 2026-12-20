"""Remove a file under an upheld takedown: the end of a notice-and-takedown (issue #1213).

A takedown (:mod:`app.services.takedown.takedown_service`) hides a file and keeps it, so the
action stays reversible. When the notice is upheld the file has to go: notice-and-action systems
(DMCA 17 U.S.C. 512, the EU DSA Articles 16 and 17) end an upheld notice with removal, and a
platform that keeps upheld material hidden but stored keeps the liability and the data.
:func:`remove_file` is that end, and the only takedown path that takes the chat content derived
from the file with it: it destroys the file through ``purge_media_file`` with
``DestroyTrigger.LEGAL_REMOVAL`` (answers withdrawn, scopes stripped, cache bumped). Releasing a
takedown and deleting the file afterwards is an ordinary delete and keeps the chat.

What it requires, checked under the file's row lock before anything is written:

* the actor's authority covers the takedown (:func:`assert_may_remove`: the operator may remove
  any, an organization only its own tenant's and never the operator's);
* the file is quarantined and at least one of its links is ``upheld``;
* no hold other than the takedown's own covers it (an organization's hold, or the operator's own
  ``content_hold``): ``purge_media_file`` would refuse a held file, and a hold exists to keep the
  file, so another hold wins over the removal.

The takedown's own hold (``media_file.legal_hold`` and the storage object lock) is lifted so the
destroy can run, and put back if the destroy fails: a file that survives never loses the hold it
had. Every link of the file is closed as ``removed`` after the destroy (a crash between the two
leaves the file gone and a link still ``upheld``, which names the file by its snapshot uuid and
says what to look at; the other order could leave a surviving file marked removed).

It owns its transactions, like the sibling takedown actions, and the route is a thin adapter
over it. A GDPR erasure that was deferred while the takedown's hold stood is finished by the
scheduled erasure sweep; unlike a release, a removal does not nudge it (a service does not
dispatch a task: ``import-linter``).
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import NoReturn

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.enums import TakedownLinkStatus
from app.models.media import MediaFile
from app.services.chat.derived_message_policy import DestroyTrigger
from app.services.files.file_cleanup_service import purge_media_file
from app.services.holds.hold_guard import LEGAL_HOLD_ERROR_CODE
from app.services.holds.hold_guard import HoldRefusedError
from app.services.holds.hold_guard import HoldState
from app.services.holds.hold_guard import hold_state
from app.services.takedown.takedown_authority import CODE_NOT_FOUND
from app.services.takedown.takedown_authority import TakedownActor
from app.services.takedown.takedown_authority import assert_may_remove
from app.services.takedown.takedown_notice_service import TakedownNoticeError
from app.services.takedown.takedown_notices import audit_takedown
from app.services.takedown.takedown_record_queries import links_in_force_of_file
from app.services.takedown.takedown_record_queries import lock_file_row
from app.services.takedown.takedown_record_queries import mark_links_removed
from app.services.takedown.takedown_service import lock_and_authorize

__all__ = [
    "CODE_REMOVAL_FAILED",
    "CODE_REMOVAL_NOT_UPHELD",
    "REMOVAL_HOLD_REFUSAL",
    "RemovalResult",
    "remove_file",
]

logger = logging.getLogger(__name__)

CODE_REMOVAL_NOT_UPHELD = "takedown_removal_not_upheld"
CODE_REMOVAL_FAILED = "takedown_removal_failed"
#: Audit ``error_code`` of a removal whose destroy finished but whose links could not be closed.
CODE_LINK_NOT_RECORDED = "takedown_removal_link_not_recorded"
#: Audit ``error_code`` of a removal that left a copy in object storage or the search index.
CODE_RESIDUAL_COPIES = "takedown_removal_residual_copies"

#: Refusal text when another hold covers the file. Fixed: a refusal never echoes a hold's reason.
REMOVAL_HOLD_REFUSAL = (
    "refused: another legal hold covers this file, so it cannot be removed. Release that hold "
    "first; the takedown stays in place."
)


@dataclass(frozen=True)
class RemovalResult:
    """What one removal did. Ids and counts only."""

    file_uuid: str
    link_uuids: tuple[str, ...]
    chat_messages_withdrawn: int
    #: Copies in object storage or the search index the destroy could not remove.
    residual_errors: int
    #: ``False`` when the links could not be closed after the file was destroyed.
    link_recorded: bool

    @property
    def complete(self) -> bool:
        """Whether every copy is gone and the record says so."""
        return self.residual_errors == 0 and self.link_recorded


@dataclass(frozen=True)
class _FileSnapshot:
    """The few columns the audit and the cleanup need once the row is gone."""

    id: int
    uuid: uuid_pkg.UUID
    user_id: int
    organization_id: int | None
    storage_path: str | None

    @classmethod
    def of(cls, file: MediaFile) -> _FileSnapshot:
        """Read the columns off a loaded row."""
        return cls(
            id=int(file.id),
            uuid=file.uuid,
            user_id=int(file.user_id),
            organization_id=int(file.organization_id) if file.organization_id else None,
            storage_path=str(file.storage_path) if file.storage_path else None,
        )

    def audit_file(self) -> MediaFile:
        """A transient row carrying what ``audit_takedown`` reads (never added to a session)."""
        return MediaFile(
            id=self.id, uuid=self.uuid, user_id=self.user_id, organization_id=self.organization_id
        )


@dataclass(frozen=True)
class _Request:
    """Who asked, and from where: what every audit event of one removal carries."""

    actor: TakedownActor
    source_ip: str
    user_agent: str


def _fail(
    db: Session,
    snapshot: _FileSnapshot,
    request: _Request,
    *,
    code: str,
    extra: dict | None = None,
) -> None:
    """End the transaction (releasing the row lock) and audit the refusal."""
    db.rollback()
    audit_takedown(
        AuditEventType.ADMIN_FILE_REMOVE,
        actor=request.actor,
        file=snapshot.audit_file(),
        source_ip=request.source_ip,
        user_agent=request.user_agent,
        extra={"refused": True, **(extra or {})},
        outcome=AuditOutcome.FAILURE,
        error_code=code,
    )


def _set_object_lock(snapshot: _FileSnapshot, on: bool) -> None:
    """Mirror the takedown's hold onto the stored object (advisory)."""
    if snapshot.storage_path:
        from app.services.storage.object_controls import set_object_legal_hold

        # Advisory and never raises; it logs its own failure and returns False.
        set_object_legal_hold(snapshot.storage_path, on)


def _restore_hold(db: Session, snapshot: _FileSnapshot) -> None:
    """Put the takedown's own hold back on a file the destroy left in place."""
    db.rollback()
    row = lock_file_row(db, snapshot.id)
    if row is not None:
        row.legal_hold = True
        db.commit()
    _set_object_lock(snapshot, True)


def remove_file(
    db: Session,
    file: MediaFile,
    *,
    actor: TakedownActor,
    reason: str | None = None,
    source_ip: str = "",
    user_agent: str = "",
) -> RemovalResult:
    """Destroy a file whose takedown was upheld, with the chat content derived from it.

    Args:
        db: Database session.
        file: The file to remove.
        actor: Who is acting and with which authority.
        reason: Optional free text, kept as the outcome note of every link and in the audit
            event.
        source_ip: Client IP address, recorded on the audit event.
        user_agent: Client user agent, recorded on the audit event.

    Returns:
        What was done. ``complete`` is false when a copy survived the destroy or the links
        could not be closed; the file row is gone either way.

    Raises:
        TakedownRefusedError: The actor's authority does not cover the takedown.
        TakedownNoticeError: The takedown is not upheld (409), the file vanished meanwhile
            (404), or the destroy failed and the takedown was left as it was (500).
        HoldRefusedError: Another hold covers the file; nothing was changed.
    """
    snapshot = _FileSnapshot.of(file)
    previous_origin = lock_and_authorize(
        db,
        file,
        actor=actor,
        event_type=AuditEventType.ADMIN_FILE_REMOVE,
        check=assert_may_remove,
        source_ip=source_ip,
        user_agent=user_agent,
    )
    request = _Request(actor, source_ip, user_agent)

    links = links_in_force_of_file(db, snapshot.id)
    if not file.is_quarantined or not any(
        link.status == TakedownLinkStatus.UPHELD.value for link in links
    ):
        _fail(db, snapshot, request, code=CODE_REMOVAL_NOT_UPHELD)
        raise TakedownNoticeError(
            CODE_REMOVAL_NOT_UPHELD,
            409,
            "Only a file whose takedown has been upheld can be removed",
        )

    state = hold_state(db, snapshot.id)
    other_holds = HoldState(
        platform_flag=False,
        org_hold_uuids=state.org_hold_uuids,
        platform_hold_uuids=state.platform_hold_uuids,
    )
    if other_holds.held:
        _fail(
            db,
            snapshot,
            request,
            code=LEGAL_HOLD_ERROR_CODE,
            extra={"held_by": other_holds.held_by},
        )
        raise HoldRefusedError({snapshot.id: other_holds})

    link_ids = [int(link.id) for link in links]
    link_uuids = tuple(str(link.uuid) for link in links)
    had_own_hold = bool(file.legal_hold)
    file.legal_hold = False
    db.commit()
    if had_own_hold:
        _set_object_lock(snapshot, False)

    outcome = purge_media_file(db, file, trigger=DestroyTrigger.LEGAL_REMOVAL)
    if not outcome.get("deleted"):
        _destroy_failed(db, snapshot, request, outcome, had_own_hold=had_own_hold)

    when = datetime.now(UTC)
    link_recorded = True
    try:
        mark_links_removed(db, link_ids, when=when, note=reason)
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        link_recorded = False
        logger.exception(
            "File %s was removed but its takedown links could not be closed", snapshot.uuid
        )
    result = RemovalResult(
        file_uuid=str(snapshot.uuid),
        link_uuids=link_uuids,
        chat_messages_withdrawn=int(outcome.get("chat_messages_withdrawn", 0)),
        residual_errors=len(outcome.get("residual_errors", [])),
        link_recorded=link_recorded,
    )
    extra: dict = {
        "cleared_legal_hold": had_own_hold,
        "previous_origin": previous_origin.value if previous_origin else None,
        "link_uuids": list(link_uuids),
        "chat_messages_withdrawn": result.chat_messages_withdrawn,
        "residual_errors": result.residual_errors,
    }
    if reason:
        extra["reason"] = reason
    audit_takedown(
        AuditEventType.ADMIN_FILE_REMOVE,
        actor=actor,
        file=snapshot.audit_file(),
        source_ip=source_ip,
        user_agent=user_agent,
        extra=extra,
        outcome=AuditOutcome.SUCCESS if result.complete else AuditOutcome.PARTIAL,
        error_code=(
            None
            if result.complete
            else (CODE_RESIDUAL_COPIES if result.residual_errors else CODE_LINK_NOT_RECORDED)
        ),
    )
    logger.info(f"File {snapshot.uuid} removed under an upheld takedown by {actor.role_label}")
    return result


def _destroy_failed(
    db: Session,
    snapshot: _FileSnapshot,
    request: _Request,
    outcome: dict,
    *,
    had_own_hold: bool,
) -> NoReturn:
    """Leave the takedown as it was after a destroy that did not delete the row (always raises)."""
    if outcome.get("already_deleted"):
        _fail(db, snapshot, request, code=CODE_NOT_FOUND)
        raise TakedownNoticeError(CODE_NOT_FOUND, 404, "File not found")
    if had_own_hold:
        _restore_hold(db, snapshot)
    refused = outcome.get("refused_legal_hold")
    code = LEGAL_HOLD_ERROR_CODE if refused else CODE_REMOVAL_FAILED
    _fail(db, snapshot, request, code=code)
    if refused:
        raise HoldRefusedError({snapshot.id: outcome["hold_state"]})
    raise TakedownNoticeError(
        CODE_REMOVAL_FAILED,
        500,
        "The file could not be removed. The takedown and its hold are unchanged; try again",
    )

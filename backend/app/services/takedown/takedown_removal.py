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
* no hold other than the takedown's own covers it: an organization's hold, the operator's own
  ``content_hold``, or a platform flag the takedown did not place (a hold kept on purpose by
  ``release(clear_legal_hold=False)`` is the operator's, and an organization never owns the flag).
  ``purge_media_file`` would refuse a held file, and a hold exists to keep the file.

How it destroys, and why that is safe to race:

* The takedown's own hold is lifted in the same transaction as the purge's first step, under the
  row lock this module already holds, so nobody sees the file unheld and still quarantined.
* The stores are destroyed with no transaction open (the purge's design), so a release, a new
  hold or a new notice can land then. The purge therefore rechecks, under the row lock and before
  the row delete, that the file is still quarantined with an ``upheld`` link
  (:func:`upheld_takedown_pred`) and still unheld. If not, the row is kept; the answer says the
  copies are already destroyed (``removed: false``, audited ``partial``) and the takedown's hold is
  put back only when the takedown still stands (a release's own outcome is never undone).
* The links are closed, and the audit event staged, INSIDE the purge's row-delete transaction
  (``before_delete``): the destroy and the record of it commit together or not at all. Links are
  closed by file and by what is in force at that moment, so a notice recorded during the destroy is
  closed too and a link a release closed is left alone. The upheld decision's own outcome time and
  note are kept; ``removed_at`` is the removal.

A file another path destroyed first (an erasure, a purge) is a 404 here: nothing is left to remove,
and a removal must not claim a destroy it did not make. That path has its own record, and the link
stays ``upheld`` with its file gone, which the notice screen shows as a deleted file.

On a bucket with object lock the stored object may outlive the row (reported ``partial``, with the
residual copies counted) and need manual cleanup: ``docs/security/abuse-and-takedown.md``.

A GDPR erasure that was deferred while the takedown's hold stood is finished by the scheduled erasure
sweep; unlike a release, a removal does not nudge it (a service does not dispatch a task:
``import-linter``). The route is a thin adapter over this module.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.core.enums import TakedownLinkStatus
from app.core.enums import TakedownOrigin
from app.models.media import MediaFile
from app.services.audit import audit_outbox
from app.services.chat.derived_message_policy import DerivedMessageResult
from app.services.chat.derived_message_policy import DestroyTrigger
from app.services.files.file_cleanup_queries import file_is_eligible
from app.services.files.file_cleanup_service import PURGE_NOT_ELIGIBLE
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
from app.services.takedown.takedown_notices import stage_takedown_audit
from app.services.takedown.takedown_record_queries import close_links_as_removed
from app.services.takedown.takedown_record_queries import links_in_force_of_file
from app.services.takedown.takedown_record_queries import lock_file_row
from app.services.takedown.takedown_record_queries import upheld_takedown_pred
from app.services.takedown.takedown_service import lock_and_authorize

__all__ = [
    "CODE_REMOVAL_FAILED",
    "CODE_REMOVAL_NOT_UPHELD",
    "CODE_STOPPED_AFTER_DESTROY",
    "REMOVAL_HOLD_REFUSAL",
    "RemovalResult",
    "remove_file",
]

logger = logging.getLogger(__name__)

CODE_REMOVAL_NOT_UPHELD = "takedown_removal_not_upheld"
CODE_REMOVAL_FAILED = "takedown_removal_failed"
#: Audit ``error_code`` of a removal whose stores were destroyed but whose row delete was stopped.
CODE_STOPPED_AFTER_DESTROY = "takedown_removal_stopped_after_destroy"
#: Audit ``error_code`` of a removal that left a copy in object storage or the search index.
CODE_RESIDUAL_COPIES = "takedown_removal_residual_copies"

#: ``RemovalResult.stopped_because`` values.
STOPPED_BY_HOLD = "legal_hold"
STOPPED_BY_CHANGE = "takedown_changed"
STOPPED_BY_ERROR = "error"

#: Refusal text when another hold covers the file. Fixed: a refusal never echoes a hold's reason.
REMOVAL_HOLD_REFUSAL = (
    "refused: another legal hold covers this file, so it cannot be removed. Release that hold "
    "first; the takedown stays in place."
)


@dataclass(frozen=True)
class RemovalResult:
    """What one removal did. Ids and counts only."""

    file_uuid: str
    #: ``False`` when the stores were destroyed but the row delete was stopped (``stopped_because``).
    removed: bool
    link_uuids: tuple[str, ...] = ()
    chat_messages_withdrawn: int = 0
    #: Copies in object storage or the search index the destroy could not remove.
    residual_errors: int = 0
    stopped_because: str | None = None

    @property
    def complete(self) -> bool:
        """Whether the row is gone and no stored copy survived."""
        return self.removed and self.residual_errors == 0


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


def _restore_hold(db: Session, snapshot: _FileSnapshot, *, had_own_hold: bool) -> bool:
    """After a destroy that did not delete the row: put the takedown's own hold back if it stands.

    Returns whether the takedown still stands (the file is quarantined with an upheld link). When it
    does not, a release or a hold has already settled the file and its own hold, and this leaves
    that outcome alone. Always ends the transaction.
    """
    db.rollback()
    row = lock_file_row(db, snapshot.id)
    if row is None:
        return False
    standing = file_is_eligible(db, snapshot.id, upheld_takedown_pred())
    if standing and had_own_hold:
        row.legal_hold = True
        db.commit()
        _set_object_lock(snapshot, True)
    else:
        db.commit()
    return standing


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
        reason: Optional free text, kept in the audit event and as the outcome note of a link that
            has none.
        source_ip: Client IP address, recorded on the audit event.
        user_agent: Client user agent, recorded on the audit event.

    Returns:
        What was done. ``removed`` is false when the stores were destroyed but the row delete was
        stopped because the takedown changed or another hold landed meanwhile (``stopped_because``);
        ``complete`` is false as well when a stored copy survived a destroy that finished.

    Raises:
        TakedownRefusedError: The actor's authority does not cover the takedown.
        TakedownNoticeError: The takedown is not upheld (409), the file is gone (404), or the
            destroy failed and the takedown was left in place (500).
        HoldRefusedError: Another hold covers the file; nothing was changed.
    """
    snapshot = _FileSnapshot.of(file)
    request = _Request(actor, source_ip, user_agent)
    previous_origin = lock_and_authorize(
        db,
        file,
        actor=actor,
        event_type=AuditEventType.ADMIN_FILE_REMOVE,
        check=assert_may_remove,
        source_ip=source_ip,
        user_agent=user_agent,
    )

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
    # The flag is the takedown's own only if the operator's takedown placed it (an in-force link
    # records that). A hold kept on purpose after a release, and any flag an organization actor
    # meets, is another hold. ``takedown_hold`` is true even when the flag is already off: a
    # retry after a crash between the purge's first commit and its delete finds it lifted, and must
    # still put it back if this attempt fails too.
    takedown_hold = actor.authority is TakedownOrigin.PLATFORM and any(
        link.legal_hold_placed for link in links
    )
    lifting_now = state.platform_flag and takedown_hold
    held_extra = {"cleared_legal_hold": lifting_now, "takedown_hold": takedown_hold}
    other_holds = HoldState(
        platform_flag=state.platform_flag and not takedown_hold,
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

    recorded: dict[str, Any] = {}

    def record(
        session: Session, residual: list[dict[str, Any]], derived: DerivedMessageResult
    ) -> None:
        """Close the links and stage the audit event in the row delete's own transaction."""
        link_uuids = close_links_as_removed(
            session, snapshot.id, when=datetime.now(UTC), note=reason
        )
        extra: dict = {
            **held_extra,
            "previous_origin": previous_origin.value if previous_origin else None,
            "link_uuids": [str(u) for u in link_uuids],
            "chat_messages_withdrawn": derived.withdrawn,
            "residual_errors": len(residual),
        }
        if reason:
            extra["reason"] = reason
        stage_takedown_audit(
            session,
            AuditEventType.ADMIN_FILE_REMOVE,
            actor=actor,
            file=snapshot.audit_file(),
            source_ip=source_ip,
            user_agent=user_agent,
            extra=extra,
            outcome=AuditOutcome.PARTIAL if residual else AuditOutcome.SUCCESS,
            error_code=CODE_RESIDUAL_COPIES if residual else None,
        )
        recorded.update(
            link_uuids=tuple(str(u) for u in link_uuids),
            chat_messages_withdrawn=derived.withdrawn,
            residual_errors=len(residual),
        )

    if lifting_now:
        # Pending in this transaction (flushed, not committed): the purge's own row-locked first
        # step sees it and its first commit makes it durable, with no moment where the file is
        # unheld and unlocked.
        file.legal_hold = False
        db.flush()
        _set_object_lock(snapshot, False)

    outcome = purge_media_file(
        db,
        file,
        eligible=upheld_takedown_pred(),
        trigger=DestroyTrigger.LEGAL_REMOVAL,
        before_delete=record,
    )
    if outcome.get("deleted"):
        audit_outbox.deliver_staged(db)
        logger.info(f"File {snapshot.uuid} removed under an upheld takedown by {actor.role_label}")
        # The staged record counted the residuals known at the row delete; the purge's last step
        # (the surviving centroids' refresh) runs after the commit and can add more.
        total = len(outcome.get("residual_errors", []))
        if total > recorded["residual_errors"]:
            audit_takedown(
                AuditEventType.ADMIN_FILE_REMOVE,
                actor=actor,
                file=snapshot.audit_file(),
                source_ip=source_ip,
                user_agent=user_agent,
                extra={
                    "link_uuids": list(recorded["link_uuids"]),
                    "residual_errors": total,
                    "residual_after_commit": total - recorded["residual_errors"],
                },
                outcome=AuditOutcome.PARTIAL,
                error_code=CODE_RESIDUAL_COPIES,
            )
        return RemovalResult(
            file_uuid=str(snapshot.uuid),
            removed=True,
            link_uuids=recorded["link_uuids"],
            chat_messages_withdrawn=recorded["chat_messages_withdrawn"],
            residual_errors=total,
        )
    return _not_deleted(
        db, snapshot, request, outcome, takedown_hold=takedown_hold, held_extra=held_extra
    )


def _not_deleted(
    db: Session,
    snapshot: _FileSnapshot,
    request: _Request,
    outcome: dict[str, Any],
    *,
    takedown_hold: bool,
    held_extra: dict[str, bool],
) -> RemovalResult:
    """Settle a purge that did not delete the row: raise, or report the partial removal."""
    if outcome.get("already_deleted"):
        _fail(db, snapshot, request, code=CODE_NOT_FOUND)
        raise TakedownNoticeError(CODE_NOT_FOUND, 404, "File not found")
    standing = _restore_hold(db, snapshot, had_own_hold=takedown_hold)
    refused = bool(outcome.get("refused_legal_hold"))
    if outcome.get("aborted_after_destroy") or outcome.get("stores_destroyed"):
        # The stores were already destroyed when the recheck found the file changed or held, or
        # when a later step failed: say what was done, not that nothing was.
        residual = len(outcome.get("residual_errors", []))
        if refused:
            stopped = STOPPED_BY_HOLD
        elif outcome.get("aborted_after_destroy"):
            stopped = STOPPED_BY_CHANGE
        else:
            stopped = STOPPED_BY_ERROR
        audit_takedown(
            AuditEventType.ADMIN_FILE_REMOVE,
            actor=request.actor,
            file=snapshot.audit_file(),
            source_ip=request.source_ip,
            user_agent=request.user_agent,
            extra={
                "stopped_because": stopped,
                "takedown_still_stands": standing,
                "residual_errors": residual,
                **held_extra,
            },
            outcome=AuditOutcome.PARTIAL,
            error_code=CODE_STOPPED_AFTER_DESTROY,
        )
        logger.error(
            f"File {snapshot.uuid}: removal stopped after its stores were destroyed ({stopped})"
        )
        return RemovalResult(
            file_uuid=str(snapshot.uuid),
            removed=False,
            residual_errors=residual,
            stopped_because=stopped,
        )
    if refused:
        _fail(db, snapshot, request, code=LEGAL_HOLD_ERROR_CODE, extra=held_extra)
        raise HoldRefusedError({snapshot.id: outcome["hold_state"]})
    if outcome.get("error") == PURGE_NOT_ELIGIBLE:
        _fail(db, snapshot, request, code=CODE_REMOVAL_NOT_UPHELD, extra=held_extra)
        raise TakedownNoticeError(
            CODE_REMOVAL_NOT_UPHELD, 409, "The takedown changed while the file was being removed"
        )
    _fail(db, snapshot, request, code=CODE_REMOVAL_FAILED, extra=held_extra)
    raise TakedownNoticeError(
        CODE_REMOVAL_FAILED,
        500,
        "The file could not be removed. The takedown stays in place; try again",
    )

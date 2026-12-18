"""Data subject requests: receive, move, extend, link, close (issue #1132).

The request log is a workflow, not a mailbox: every request has a deadline from the moment it is
received (``privacy.dsr_response_days``, GDPR Art. 12(3): one month; CCPA: 45 days), moves forward
through a fixed set of statuses, can be extended once and only up to ``DSR_MAX_EXTENSION_DAYS``,
and is closed with an outcome so the log shows how every request was answered (Art. 5(2)
accountability). Overdue requests are a view (``dsr_queries.overdue_page``), not a notification.

Statuses (the database holds the same set as CHECK ``ck_dsr_status``)::

    received -> in_progress -> completed | rejected
    received | in_progress  -> rejected          (a request refused at once)
    received | in_progress  -> cancelled         (the subject withdrew it)

Every status change is ONE conditional ``UPDATE`` through ``dsr_queries.transition`` whose
predicate names the statuses it may leave, so two people acting at once cannot both win; the loser
gets ``409 not_open``. Helpers never commit and write no audit event: the route does both, after
the change, with ids and codes only.
"""

from __future__ import annotations

import uuid as uuid_pkg
from dataclasses import dataclass
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import TYPE_CHECKING

from app.core.privacy_defaults import DSR_MAX_EXTENSION_DAYS
from app.core.privacy_defaults import PRIVACY_DSR_LOG_RETENTION_DAYS_KEY
from app.core.privacy_defaults import PRIVACY_DSR_RESPONSE_DAYS_KEY
from app.models.data_subject_request import DSR_CHANNELS
from app.models.data_subject_request import DSR_EXTENSION_REASON_MAX
from app.models.data_subject_request import DSR_KINDS
from app.models.data_subject_request import DSR_OPEN_STATUSES
from app.models.data_subject_request import DSR_RESPONSE_NOTE_MAX
from app.models.data_subject_request import DataSubjectRequest
from app.models.privacy_export import PrivacyExport
from app.services.privacy import dsr_link_queries
from app.services.privacy import dsr_queries
from app.services.privacy.settings_values import int_setting

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from app.models.speaker import SpeakerProfile
    from app.models.user import User

#: A request recorded after the fact may not claim to have arrived longer ago than this.
MAX_BACKDATE_DAYS = 365
#: Clock skew allowed on a recorded ``received_at``.
_SKEW = timedelta(minutes=5)

#: Moves a person with the right to handle requests may make: new status -> statuses it leaves.
ADMIN_TRANSITIONS: dict[str, tuple[str, ...]] = {
    "in_progress": ("received",),
    "completed": ("in_progress",),
    "rejected": ("received", "in_progress"),
}
#: The outcomes each closing status accepts.
CLOSING_OUTCOMES: dict[str, tuple[str, ...]] = {
    "completed": ("fulfilled", "partially_fulfilled", "no_data"),
    "rejected": ("refused_identity", "refused_exemption"),
}
SUBJECT_CANCEL_FROM = DSR_OPEN_STATUSES


class DsrError(Exception):
    """A refusal with a stable code; the route maps it to its status."""

    def __init__(self, code: str, status: int = 409) -> None:
        """Carry the stable ``code`` and the HTTP ``status`` the route answers with."""
        super().__init__(code)
        self.code = code
        self.status = status


@dataclass(frozen=True)
class Received:
    """A request just recorded and the export (if any) the route must dispatch after commit."""

    request: DataSubjectRequest
    export_to_dispatch: PrivacyExport | None = None


def now() -> datetime:
    """The current time, one definition for deadlines and the overdue view."""
    return datetime.now(UTC)


def response_days(db: Session) -> int:
    """Days to answer a request, from the privacy settings."""
    return int_setting(db, PRIVACY_DSR_RESPONSE_DAYS_KEY)


def effective_due(row: DataSubjectRequest) -> datetime:
    """The deadline that applies: the extended one when there is one."""
    return row.extended_due_at or row.due_at


def is_overdue(row: DataSubjectRequest, at: datetime | None = None) -> bool:
    """An open request past its effective deadline."""
    return row.status in DSR_OPEN_STATUSES and effective_due(row) < (at or now())


def _retain_until(db: Session, closed_at: datetime) -> datetime | None:
    days = int_setting(db, PRIVACY_DSR_LOG_RETENTION_DAYS_KEY)
    return closed_at + timedelta(days=days) if days > 0 else None


def create(
    db: Session,
    *,
    kind: str,
    channel: str,
    organization_id: int | None,
    subject_user: User | None = None,
    subject_reference: str | None = None,
    profile: SpeakerProfile | None = None,
    requested_by_user_id: int | None = None,
    message: str | None = None,
    received_at: datetime | None = None,
) -> DataSubjectRequest:
    """Record a request and start its clock at ``received_at`` (default: now).

    Raises:
        DsrError: ``invalid_kind`` / ``invalid_channel`` (422), ``subject_required`` (422) when
            no person, reference or profile is named, ``received_at_out_of_range`` (422).
    """
    if kind not in DSR_KINDS:
        raise DsrError("invalid_kind", 422)
    if channel not in DSR_CHANNELS:
        raise DsrError("invalid_channel", 422)
    if subject_user is None and not subject_reference and profile is None:
        raise DsrError("subject_required", 422)
    current = now()
    moment = received_at or current
    if moment > current + _SKEW or moment < current - timedelta(days=MAX_BACKDATE_DAYS):
        raise DsrError("received_at_out_of_range", 422)
    return dsr_queries.insert_request(
        db,
        organization_id=organization_id,
        kind=kind,
        status="received",
        channel=channel,
        subject_user_id=int(subject_user.id) if subject_user is not None else None,
        subject_user_uuid=subject_user.uuid if subject_user is not None else None,
        subject_reference=subject_reference or None,
        speaker_profile_id=int(profile.id) if profile is not None else None,
        requested_by_user_id=requested_by_user_id,
        message=message or None,
        received_at=moment,
        due_at=moment + timedelta(days=response_days(db)),
    )


def _must_move(row: DataSubjectRequest | None) -> DataSubjectRequest:
    if row is None:
        raise DsrError("not_open")
    return row


def start(
    db: Session, request: DataSubjectRequest, *, handler_id: int | None
) -> DataSubjectRequest:
    """``received`` -> ``in_progress``.

    Raises:
        DsrError: ``not_open`` (409) when the request is no longer ``received``.
    """
    return _must_move(
        dsr_queries.transition(
            db,
            int(request.id),
            from_statuses=ADMIN_TRANSITIONS["in_progress"],
            values={"status": "in_progress", "handled_by_user_id": handler_id},
        )
    )


def _check_start(request: DataSubjectRequest) -> None:
    if request.status not in ADMIN_TRANSITIONS["in_progress"]:
        raise DsrError("not_open")


def _check_close(
    request: DataSubjectRequest, status: str, outcome: str, response_note: str | None
) -> str | None:
    """The cleaned note when closing as ``status`` with ``outcome`` is allowed; else the error."""
    if status not in CLOSING_OUTCOMES:
        raise DsrError("invalid_status", 422)
    if outcome not in CLOSING_OUTCOMES[status]:
        raise DsrError("invalid_outcome", 422)
    note = (response_note or "").strip() or None
    if status == "rejected" and note is None:
        raise DsrError("note_required", 422)
    if note is not None and len(note) > DSR_RESPONSE_NOTE_MAX:
        raise DsrError("note_too_long", 422)
    if request.status not in ADMIN_TRANSITIONS[status]:
        raise DsrError("not_open")
    return note


def close(
    db: Session,
    request: DataSubjectRequest,
    *,
    status: str,
    outcome: str,
    response_note: str | None,
    handler_id: int | None,
) -> DataSubjectRequest:
    """Close with ``completed`` or ``rejected`` and an outcome the status accepts.

    Raises:
        DsrError: ``invalid_status`` / ``invalid_outcome`` (422), ``note_required`` (422: a
            refusal must say why), ``not_open`` (409) for a request not in a status that may
            move this way.
    """
    note = _check_close(request, status, outcome, response_note)
    closed_at = now()
    return _must_move(
        dsr_queries.transition(
            db,
            int(request.id),
            from_statuses=ADMIN_TRANSITIONS[status],
            values={
                "status": status,
                "outcome": outcome,
                "response_note": note,
                "completed_at": closed_at,
                "handled_by_user_id": handler_id,
                "retain_until": _retain_until(db, closed_at),
            },
        )
    )


def cancel_by_subject(db: Session, request: DataSubjectRequest) -> DataSubjectRequest:
    """The subject withdraws an open request. Raises ``DsrError("not_open")`` once closed."""
    closed_at = now()
    return _must_move(
        dsr_queries.transition(
            db,
            int(request.id),
            from_statuses=SUBJECT_CANCEL_FROM,
            values={
                "status": "cancelled",
                "outcome": "withdrawn_by_subject",
                "completed_at": closed_at,
                "retain_until": _retain_until(db, closed_at),
            },
        )
    )


def _check_extension(request: DataSubjectRequest, extended_due_at: datetime, reason: str) -> str:
    """The cleaned reason when this extension is allowed; else the error."""
    why = (reason or "").strip()
    if not why:
        raise DsrError("reason_required", 422)
    if len(why) > DSR_EXTENSION_REASON_MAX:
        raise DsrError("reason_too_long", 422)
    if request.status not in DSR_OPEN_STATUSES:
        raise DsrError("not_open")
    if request.extended_due_at is not None:
        raise DsrError("already_extended")
    if extended_due_at <= request.due_at:
        raise DsrError("extension_not_later", 422)
    if extended_due_at > request.due_at + timedelta(days=DSR_MAX_EXTENSION_DAYS):
        raise DsrError("extension_too_long", 422)
    return why


def extend(
    db: Session,
    request: DataSubjectRequest,
    *,
    extended_due_at: datetime,
    reason: str,
) -> DataSubjectRequest:
    """Push the deadline out, once, with a reason, by at most ``DSR_MAX_EXTENSION_DAYS``.

    Raises:
        DsrError: ``already_extended`` (409), ``not_open`` (409), ``reason_required`` /
            ``extension_not_later`` / ``extension_too_long`` (422).
    """
    why = _check_extension(request, extended_due_at, reason)
    row = dsr_queries.transition(
        db,
        int(request.id),
        from_statuses=DSR_OPEN_STATUSES,
        values={"extended_due_at": extended_due_at, "extension_reason": why},
    )
    if row is None:
        raise DsrError("not_open")
    return row


def _resolve_links(
    db: Session,
    request: DataSubjectRequest,
    export_uuid: uuid_pkg.UUID | None,
    erasure_ledger_uuid: uuid_pkg.UUID | None,
    consent_record_uuid: uuid_pkg.UUID | None,
) -> dict[str, int]:
    """The columns to set for the objects named, each checked against the request's subject."""
    if request.status not in DSR_OPEN_STATUSES:
        raise DsrError("not_open")
    values: dict[str, int] = {}
    subject_id = request.subject_user_id
    subject_uuid = request.subject_user_uuid
    if export_uuid is not None:
        found = dsr_link_queries.export_owner(db, export_uuid)
        if found is None or subject_id is None or found[1] != int(subject_id):
            raise DsrError("link_mismatch")
        if request.organization_id is not None and found[2] not in (None, request.organization_id):
            raise DsrError("link_mismatch")
        values["privacy_export_id"] = found[0]
    if erasure_ledger_uuid is not None:
        ledger = dsr_link_queries.ledger_subject(db, erasure_ledger_uuid)
        if ledger is None or subject_uuid is None or ledger[1] != subject_uuid:
            raise DsrError("link_mismatch")
        values["erasure_ledger_id"] = ledger[0]
    if consent_record_uuid is not None:
        record = dsr_link_queries.consent_record_owner(db, consent_record_uuid)
        if record is None or subject_id is None or record[1] != int(subject_id):
            raise DsrError("link_mismatch")
        values["consent_record_id"] = record[0]
    return values


def link(
    db: Session,
    request: DataSubjectRequest,
    *,
    export_uuid: uuid_pkg.UUID | None = None,
    erasure_ledger_uuid: uuid_pkg.UUID | None = None,
    consent_record_uuid: uuid_pkg.UUID | None = None,
) -> DataSubjectRequest:
    """Point an open request at the export, ledger entry or consent record that answers it.

    Each object must belong to the request's subject. A uuid that is unknown and one that belongs
    to someone else answer the same ``link_mismatch`` (409), so a link is no way to probe for
    another person's objects.

    Raises:
        DsrError: ``link_mismatch`` (409), ``not_open`` (409).
    """
    values = _resolve_links(db, request, export_uuid, erasure_ledger_uuid, consent_record_uuid)
    if not values:
        return request
    return _must_move(
        dsr_queries.transition(
            db, int(request.id), from_statuses=DSR_OPEN_STATUSES, values=dict(values)
        )
    )


def assert_exportable_for(
    db: Session, request: DataSubjectRequest, *, owner_id: int, organization_id: int | None
) -> None:
    """Refuse (``link_mismatch``) before an export is created that this request could not link.

    The rule is :func:`link`'s, applied to an export that does not exist yet, so a refused link
    never leaves a created export behind.
    """
    if request.status not in DSR_OPEN_STATUSES:
        raise DsrError("not_open")
    if request.subject_user_id is None or int(request.subject_user_id) != owner_id:
        raise DsrError("link_mismatch")
    if request.organization_id is not None and organization_id not in (
        None,
        request.organization_id,
    ):
        raise DsrError("link_mismatch")


def attach_export(db: Session, request: DataSubjectRequest, export: PrivacyExport) -> None:
    """Link an export this module's caller just created, and mark the request in progress."""
    row = dsr_queries.transition(
        db,
        int(request.id),
        from_statuses=("received",),
        values={"privacy_export_id": int(export.id), "status": "in_progress"},
    )
    if row is not None:
        request.privacy_export_id = export.id
        request.status = "in_progress"


def attach_erasure(db: Session, request: DataSubjectRequest, ledger_id: int) -> None:
    """Link the self-service erasure ledger entry, and mark the request in progress."""
    row = dsr_queries.transition(
        db,
        int(request.id),
        from_statuses=("received",),
        values={"erasure_ledger_id": ledger_id, "status": "in_progress"},
    )
    if row is not None:
        request.erasure_ledger_id = ledger_id
        request.status = "in_progress"


def receive_self_service(
    db: Session,
    *,
    user: User,
    organization_id: int | None,
    kind: str,
    message: str | None,
    profile_uuid: uuid_pkg.UUID | None,
    reauthenticated: bool,
) -> Received:
    """A person's own request, with the shortcut their kind allows.

    * ``access`` / ``export``: queues the archive when self-service export is on (the profile's
      when one is named, else the account's) and moves the request to ``in_progress`` with the
      export linked. The route dispatches ``export_to_dispatch`` after it commits.
    * ``erasure``: when self-service erasure is on AND the caller re-authenticated, opens the
      existing scheduled self-erasure and links its ledger entry. Otherwise the request waits
      for an administrator. Nothing destructive happens without the re-authentication.
    * every other kind waits for an administrator.

    Raises:
        DsrError: ``profile_not_found`` (404) for a profile that is not the person's, from
            :func:`create`, or the self-erasure refusal under its own code (409, 503
            ``ledger_unavailable``).
    """
    from app.services.privacy import export_collect_queries
    from app.services.privacy import self_erasure_service
    from app.services.privacy.export import service as export_service

    profile: SpeakerProfile | None = None
    if profile_uuid is not None:
        profile = export_collect_queries.owned_profile(db, profile_uuid, int(user.id))
        if profile is None:
            raise DsrError("profile_not_found", 404)
    entry = None
    if kind == "erasure" and reauthenticated and self_erasure_service.is_enabled(db):
        # First, so a refusal (an open request, the last super administrator) records nothing.
        try:
            entry = self_erasure_service.request_self_erasure(db, user)
        except self_erasure_service.SelfErasureError as error:
            raise DsrError(
                error.code, 503 if error.code == "ledger_unavailable" else 409
            ) from error
    row = create(
        db,
        kind=kind,
        channel="self_service",
        organization_id=organization_id,
        subject_user=user,
        profile=profile,
        requested_by_user_id=int(user.id),
        message=message,
    )
    if entry is not None:
        attach_erasure(db, row, int(entry.id))
    if kind in ("access", "export") and export_service.self_service_enabled(db):
        export, created = export_service.request_export(
            db,
            user_id=int(user.id),
            scope="profile" if profile is not None else "account",
            speaker_profile_id=int(profile.id) if profile is not None else None,
            requested_by_user_id=int(user.id),
        )
        attach_export(db, row, export)
        return Received(row, export if created else None)
    return Received(row, None)


def apply_update(
    db: Session,
    row: DataSubjectRequest,
    *,
    handler_id: int | None,
    status: str | None = None,
    outcome: str | None = None,
    response_note: str | None = None,
    extended_due_at: datetime | None = None,
    extension_reason: str | None = None,
    export_uuid: uuid_pkg.UUID | None = None,
    erasure_ledger_uuid: uuid_pkg.UUID | None = None,
    consent_record_uuid: uuid_pkg.UUID | None = None,
) -> tuple[DataSubjectRequest, list[str]]:
    """An administrator's PATCH: extend, link, then move, in that order, in one transaction.

    Returns the request and the names of what changed (``extension``, ``links``, ``status``) for
    the audit event. The caller commits, or rolls back when this raises: a refusal half way leaves
    nothing changed.

    Raises:
        DsrError: whatever the step refuses (see :func:`extend`, :func:`link`, :func:`start`,
            :func:`close`).
    """
    # Every refusal is decided from the loaded row BEFORE the first write, so a refused patch has
    # written nothing (a request is never half-extended, half-linked).
    if extended_due_at is not None and extension_reason is not None:
        _check_extension(row, extended_due_at, extension_reason)
    if export_uuid or erasure_ledger_uuid or consent_record_uuid:
        _resolve_links(db, row, export_uuid, erasure_ledger_uuid, consent_record_uuid)
    if status == "in_progress":
        _check_start(row)
    elif status in ("completed", "rejected"):
        _check_close(row, status, outcome or "", response_note)
    changes: list[str] = []
    current = row
    if extended_due_at is not None and extension_reason is not None:
        current = extend(db, current, extended_due_at=extended_due_at, reason=extension_reason)
        changes.append("extension")
    if export_uuid or erasure_ledger_uuid or consent_record_uuid:
        current = link(
            db,
            current,
            export_uuid=export_uuid,
            erasure_ledger_uuid=erasure_ledger_uuid,
            consent_record_uuid=consent_record_uuid,
        )
        changes.append("links")
    if status == "in_progress":
        current = start(db, current, handler_id=handler_id)
        changes.append("status")
    elif status in ("completed", "rejected"):
        if outcome is None:
            raise DsrError("invalid_outcome", 422)
        current = close(
            db,
            current,
            status=status,
            outcome=outcome,
            response_note=response_note,
            handler_id=handler_id,
        )
        changes.append("status")
    return current, changes

"""Write and finalise :class:`ErasureLedgerEntry` rows (GDPR Art. 17 / Art. 30, issue #442).

The only module that writes the erasure ledger. Two calls bracket every erasure:

    entry = record_request(db, subject=..., actor_kind=...)   # committed FIRST
    ...destructive work...
    record_outcome(db, entry, summary)

**The commit ordering is the point, not an implementation detail.** The entry is written
and committed *before* anything is destroyed, so a worker that dies mid-erasure leaves a
``pending`` row behind. ``tasks/erasure_reconciliation`` re-runs the (idempotent)
erasure for it on the next tick. Recording the outcome afterwards instead would mean the
one case that most needs a record — the crash — is the one case with no record.

What must NOT be recorded
-------------------------
A ledger that holds the erased personal data is not erasure. ``models/erasure`` gives
the table no free-text column at all, and this module is the matching half:

- ``_numeric_counters`` keeps only integer-valued keys from the erasure summary. In
  particular it drops ``summary["errors"]`` entirely — those entries carry file UUIDs
  and raw driver messages, which quote storage paths and filenames. Only ``error_count``
  survives, and that is a number.
- Nothing here ever reads ``user.email`` or ``organization.name``. The subject is
  identified by ``id`` + ``uuid`` only. There is no email hash: a hash of a value drawn
  from a guessable space is pseudonymous personal data (Recital 26), so keeping one
  would re-create the thing the erasure destroyed.

The database enforces both halves independently — ``ck_erasure_ledger_counters_numeric``
rejects a non-numeric ``counters`` value even if this module were changed to send one.

Every entry is also appended to the journal outside the database
(:mod:`app.services.privacy.ledger_journal`), which a restore of an older dump cannot roll
back; :func:`restore_from_journal` re-creates any journalled entry the database no longer has.
The read queries the sweeps and the permission layer use are
:mod:`app.services.privacy.ledger_queries`.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from typing import Any

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.models.erasure import ErasureLedgerEntry
from app.services.privacy import erasure_ledger_queries
from app.services.privacy import ledger_journal

logger = logging.getLogger(__name__)


#: GDPR Art. 12(3): erasure must complete within one month of the request. Lives here
#: rather than in ``gdpr_erasure_service`` so the value that stamps ``sla_due_at`` and
#: the value reported to the caller cannot drift apart.
ERASURE_SLA_DAYS = 30


def start_scheduled_run(entry: ErasureLedgerEntry) -> None:
    """Move a due grace-period entry from ``deferred`` to ``pending`` for its run (no commit).

    The scheduled executor holds the row lock and commits; ``pending`` is what the
    reconciliation sweep re-runs if the worker dies mid-erasure.

    Raises:
        ValueError: The entry is not ``deferred``.
    """
    if entry.status != "deferred":
        msg = f"erasure ledger entry {entry.uuid} is {entry.status!r}, not deferred"
        raise ValueError(msg)
    entry.status = "pending"
    entry.deferred_reason = None


def reopen_entry(db: Session, entry: ErasureLedgerEntry) -> None:
    """Re-open a completed entry whose delayed receipt found a leftover, so the sweep retries.

    Never raises.
    """
    try:
        entry.status = "deferred"
        entry.deferred_reason = "error"
        entry.completed_at = None
        db.commit()
    except SQLAlchemyError as e:
        db.rollback()
        logger.exception("Erasure ledger reopen FAILED for entry %s: %s", entry.uuid, e)
        return
    _audit(entry, action="gdpr_erasure_reopened", outcome=AuditOutcome.PARTIAL)


def _iso(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _restored_state(record: dict[str, Any]) -> dict[str, Any]:
    """Status columns for a journalled entry the database lost.

    Everything comes back ``pending`` (re-erase now) EXCEPT a self-service request: it keeps its
    grace semantics (``deferred`` / ``grace_period`` / ``scheduled_for``), or ``cancelled`` when
    the last journal line says so. Re-opening a withdrawn request as ``pending`` would erase an
    account the subject chose to keep; re-opening a pending one early would skip the grace period.
    """
    if record.get("status") == "cancelled":
        return {
            "status": "cancelled",
            "scheduled_for": _iso(record.get("scheduled_for")),
            "cancelled_at": _iso(record.get("cancelled_at")),
        }
    if record.get("deferred_reason") == "grace_period" and record.get("scheduled_for"):
        return {
            "status": "deferred",
            "deferred_reason": "grace_period",
            "scheduled_for": _iso(record["scheduled_for"]),
        }
    return {"status": "pending"}


def restore_from_journal(db: Session) -> int:
    """Re-open journalled entries the database no longer has. Returns how many.

    The reconciliation sweep calls this first. After a restore of a dump taken *before*
    an erasure, the subject's rows are back **and** the ledger row that recorded the
    erasure is gone — the one case an in-database ledger cannot detect about itself.
    The journal is on the data volume (or in object storage), not in the dump, so it
    still has the entry.

    Re-created as ``pending`` with the ORIGINAL ``uuid``, ``requested_at`` and
    ``sla_due_at``: the request was made when it was made, and a restore must not reset
    the Art. 12(3) clock. Existing rows are never touched, so this is idempotent and
    safe to run on every tick.
    """
    object_backend = ledger_journal.journal_backend() == "object_storage"
    if not object_backend and not ledger_journal.journal_path().exists():
        return 0

    known = set(erasure_ledger_queries.journalled_uuids(db))
    records = (
        ledger_journal.object_journal_records(known)
        if object_backend
        else ledger_journal.file_journal_records()
    )
    if records is None:
        return 0

    # The file journal is append-only and a cancelled request is journalled a second time, so
    # the LAST line for a uuid is its state. (Object storage overwrites one key: same result.)
    latest: dict[str, dict[str, Any]] = {}
    for record in records:
        if not isinstance(record, dict):
            logger.warning("Skipping erasure journal entry that is not an object")
            continue
        if record.get("kind") == "receipt" or record.get("uuid") in known:
            continue
        latest[str(record.get("uuid"))] = record

    restored = 0
    for record in latest.values():
        try:
            db.add(
                ErasureLedgerEntry(
                    uuid=uuid_pkg.UUID(record["uuid"]),
                    subject_type=record["subject_type"],
                    subject_user_id=record.get("subject_user_id"),
                    subject_user_uuid=(
                        uuid_pkg.UUID(record["subject_user_uuid"])
                        if record.get("subject_user_uuid")
                        else None
                    ),
                    subject_organization_id=record.get("subject_organization_id"),
                    subject_organization_uuid=(
                        uuid_pkg.UUID(record["subject_organization_uuid"])
                        if record.get("subject_organization_uuid")
                        else None
                    ),
                    subject_file_uuid=(
                        uuid_pkg.UUID(record["subject_file_uuid"])
                        if record.get("subject_file_uuid")
                        else None
                    ),
                    **_restored_state(record),
                    actor_kind=record.get("actor_kind") or "system",
                    requested_at=datetime.fromisoformat(record["requested_at"]),
                    sla_due_at=datetime.fromisoformat(record["sla_due_at"]),
                    request_digest=record.get("request_digest"),
                    counters={},
                )
            )
            db.commit()
            known.add(record["uuid"])
            restored += 1
        except (
            SQLAlchemyError,
            ValueError,
            KeyError,
            TypeError,
        ) as e:  # one bad line must not stop the rest
            db.rollback()
            logger.exception(
                "Could not restore erasure journal entry %s: %s", record.get("uuid"), e
            )

    if restored:
        logger.error(
            "GDPR: %d erasure record(s) were missing from the database and have been "
            "restored from the journal — this deployment's database was rolled back "
            "past an Art. 17 erasure",
            restored,
        )
    return restored


def _numeric_counters(summary: dict[str, Any]) -> dict[str, int]:
    """Keep only the integer counters from an erasure summary.

    Everything else is dropped, and the drop is the security property rather than
    tidiness: ``summary["errors"]`` holds file UUIDs and driver messages that can quote
    filenames and storage paths, ``subject``/``organization_id`` are already columns,
    and ``complete``/``already_erased`` are booleans (``bool`` is an ``int`` subclass in
    Python but ``True`` would land in JSONB as a JSON boolean, which the CHECK rejects —
    so they are excluded explicitly rather than left to fail at INSERT).

    Args:
        summary: The dict an ``erase_*`` function returns.

    Returns:
        ``{key: int}`` for every key whose value is a plain non-boolean integer.
    """
    return {
        key: int(value)
        for key, value in summary.items()
        if isinstance(value, int) and not isinstance(value, bool)
    }


def record_request(
    db: Session,
    *,
    subject_type: str,
    subject_user_id: int | None = None,
    subject_user_uuid: uuid_pkg.UUID | None = None,
    subject_organization_id: int | None = None,
    subject_organization_uuid: uuid_pkg.UUID | None = None,
    subject_file_uuid: uuid_pkg.UUID | None = None,
    actor_kind: str = "system",
    actor_user_id: int | None = None,
    status: str = "pending",
    deferred_reason: str | None = None,
    scheduled_for: datetime | None = None,
    request_digest: str | None = None,
    requested_at: datetime | None = None,
    entry_uuid: uuid_pkg.UUID | None = None,
) -> ErasureLedgerEntry | None:
    """Open a ledger entry and COMMIT it before any data is destroyed.

    Never raises. A ledger write that fails must not abort the erasure — the deletion is
    the legally binding act and has to proceed — but the failure is logged loudly,
    because the resulting erasure is one nothing will ever reconcile.

    Args:
        db: Session. Commits.
        subject_type: One of ``models.erasure.SUBJECT_TYPES``.
        subject_user_id: The data subject's id. Stored with ``subject_user_uuid``, because a
            restored dump resets the id sequence and a later account can be issued an id
            this subject once held.
        subject_user_uuid: The data subject's uuid (see ``subject_user_id``).
        subject_organization_id: The tenant's id, for the org and org-member scopes.
        subject_organization_uuid: The tenant's uuid, for the same scopes.
        subject_file_uuid: The file's uuid, for a file erasure.
        actor_kind: One of ``models.erasure.ACTOR_KINDS`` — a category, so the entry
            stays meaningful after the actor's own account is deleted.
        actor_user_id: The acting staff member, when there is one.
        status: Only a self-service request sets this (``deferred``); the default is the
            operator path, unchanged.
        deferred_reason: Only a self-service request sets this (``grace_period``).
        scheduled_for: When a self-service request's grace period ends.
        request_digest: A self-service request's sha256 digest.
        requested_at: A self-service request's own request time; default now.
        entry_uuid: Chosen up front by a self-service request so the digest can cover it.

    Returns:
        The committed entry, or ``None`` if it could not be written.
    """
    now = requested_at or datetime.now(UTC)
    entry = ErasureLedgerEntry(
        **({"uuid": entry_uuid} if entry_uuid is not None else {}),
        subject_type=subject_type,
        subject_user_id=subject_user_id,
        subject_user_uuid=subject_user_uuid,
        subject_organization_id=subject_organization_id,
        subject_organization_uuid=subject_organization_uuid,
        subject_file_uuid=subject_file_uuid,
        status=status,
        deferred_reason=deferred_reason,
        scheduled_for=scheduled_for,
        request_digest=request_digest,
        actor_kind=actor_kind,
        actor_user_id=actor_user_id,
        requested_at=now,
        sla_due_at=now + timedelta(days=ERASURE_SLA_DAYS),
        counters={},
    )
    try:
        db.add(entry)
        db.commit()
        db.refresh(entry)
    except SQLAlchemyError as e:  # a ledger failure must not abort the erasure
        db.rollback()
        logger.exception(
            "Erasure ledger write FAILED for %s subject user=%s org=%s: %s — the erasure "
            "will proceed but nothing will reconcile it",
            subject_type,
            subject_user_id,
            subject_organization_id,
            e,
        )
        return None

    ledger_journal.append_journal(entry)
    _audit(entry, action="gdpr_erasure_requested", outcome=AuditOutcome.SUCCESS)
    return entry


def _completion_time(entry: ErasureLedgerEntry, status: str, now: datetime) -> datetime | None:
    """``completed_at`` after an outcome.

    For an ``org_member`` entry that has been resurrected it is the creation-time bound of the
    automatic re-run (rows newer than the original erasure belong to the member), so it is kept
    through a deferral and through the re-run's own completion rather than moved to ``now``.
    """
    keeps_bound = entry.subject_type == "org_member" and int(entry.resurrections_detected or 0) > 0
    if keeps_bound and entry.completed_at is not None:
        return entry.completed_at
    return now if status == "complete" else None


def record_outcome(
    db: Session,
    entry: ErasureLedgerEntry | None,
    summary: dict[str, Any],
) -> ErasureLedgerEntry | None:
    """Close (or defer) a ledger entry from the erasure summary. Never raises.

    Status is derived, not passed in, so the ledger cannot disagree with the summary the
    caller received:

    - ``legal_holds_skipped > 0`` → ``deferred`` / ``legal_hold``. The sweep retries it.
    - any other error → ``deferred`` / ``error``. Also retried: a transient object-store
      outage is exactly the case where "we tried once" is not an erasure.
    - otherwise → ``complete``, with ``completed_at`` set.

    ``deferred`` rather than ``failed`` in both cases because ``failed`` would read as
    terminal, and no erasure state here is terminal until the data is gone.
    """
    if entry is None:
        return None

    now = datetime.now(UTC)
    holds = int(summary.get("legal_holds_skipped") or 0)
    errors = summary.get("errors") or []

    if holds:
        status, reason = "deferred", "legal_hold"
    elif errors:
        status, reason = "deferred", "error"
    else:
        status, reason = "complete", None

    try:
        entry.status = status
        entry.deferred_reason = reason
        entry.legal_holds_outstanding = holds
        entry.error_count = len(errors)
        entry.counters = _numeric_counters(summary)
        entry.attempts = int(entry.attempts or 0) + 1
        entry.last_attempt_at = now
        entry.completed_at = _completion_time(entry, status, now)
        db.commit()
        db.refresh(entry)
    except SQLAlchemyError as e:  # the deletion already happened; never re-raise
        db.rollback()
        logger.exception("Erasure ledger outcome write FAILED for entry %s: %s", entry.uuid, e)
        return entry

    _audit(
        entry,
        action="gdpr_erasure_recorded",
        outcome=AuditOutcome.SUCCESS if status == "complete" else AuditOutcome.PARTIAL,
    )
    return entry


def record_resurrection(
    db: Session, entry: ErasureLedgerEntry, *, store_key: str | None = None
) -> None:
    """Note that a subject this entry says was erased has been found alive again.

    Counted rather than silently re-erased: a resurrection means a restore replayed data
    past an Art. 17 erasure, which is a compliance incident an operator needs to see even
    once the sweep has cleaned it up. Never raises.

    ``store_key`` marks an index-level finding (documents back in a search index while Postgres
    is unchanged): counted and audited, but the entry stays ``complete`` because the sweep
    re-deletes the documents itself and there is no subject row to re-erase.
    """
    try:
        entry.resurrections_detected = int(entry.resurrections_detected or 0) + 1
        entry.last_resurrection_at = datetime.now(UTC)
        if store_key is None:
            entry.status = "pending"
            entry.completed_at = None
        db.commit()
    except SQLAlchemyError as e:
        db.rollback()
        logger.exception("Erasure ledger resurrection write FAILED for entry %s: %s", entry.uuid, e)
        return

    logger.warning(
        "GDPR: erased subject is present again (ledger %s, %s) — a restore replayed data "
        "past an Art. 17 erasure; re-erasing",
        entry.uuid,
        entry.subject_type,
    )
    _audit(
        entry,
        action="gdpr_erasure_resurrection_detected",
        outcome=AuditOutcome.FAILURE,
        extra={"store_key": store_key} if store_key else None,
    )


def cancel_request(
    db: Session, entry: ErasureLedgerEntry, *, now: datetime | None = None
) -> ErasureLedgerEntry:
    """Withdraw a self-service request. Journals the cancellation (a restore must not revive it).

    Raises on a database failure: unlike an erasure, a cancel the system could not record must
    not be reported to the subject as done.
    """
    entry.status = "cancelled"
    entry.cancelled_at = now or datetime.now(UTC)
    entry.deferred_reason = None
    db.commit()
    db.refresh(entry)
    ledger_journal.append_journal(entry)
    _audit(entry, action="gdpr_self_erasure_cancelled", outcome=AuditOutcome.SUCCESS)
    return entry


def block_request(db: Session, entry: ErasureLedgerEntry, *, reason: str) -> ErasureLedgerEntry:
    """Close a due self-service request that must not run, without erasing anything.

    Recorded as ``cancelled`` (terminal, journalled so a restore cannot revive it, never retried
    by the sweep): the ledger status set has no dedicated blocked value and adding one needs a
    migration. The audit event ``gdpr_self_erasure_blocked`` carries the ``reason`` code, which
    is what tells it apart from the subject's own cancellation (that one also stamps
    ``cancelled_at``; this does not, because the append-only row guard only permits changing
    the lifecycle columns it was installed with, and ``cancelled_at`` is not among them).
    """
    entry.status = "cancelled"
    entry.deferred_reason = None
    db.commit()
    db.refresh(entry)
    ledger_journal.append_journal(entry)
    _audit(
        entry,
        action="gdpr_self_erasure_blocked",
        outcome=AuditOutcome.FAILURE,
        extra={"reason": reason},
    )
    return entry


def _audit(
    entry: ErasureLedgerEntry,
    *,
    action: str,
    outcome: AuditOutcome,
    extra: dict[str, Any] | None = None,
) -> None:
    """Emit the ledger event to the audit trail. Never raises.

    The audit stream is written to stdout and (optionally) OpenSearch — **neither of
    which is inside the Postgres dump**. That makes it the copy of the ledger that
    survives restoring a backup taken before the erasure, which is the failure the ledger
    exists to catch and which a purely in-database record could not catch about itself.

    Carries surrogate keys only, for the same reason the table has no free-text column.

    ⚠️ **``user_id`` is the ACTOR and ``target_user_id`` is the SUBJECT — the
    ambiguity issue #443 raised is now closed, not merely resolved one way.** This
    function used to put the SUBJECT in ``user_id`` (with the actor buried in
    ``details.actor_user_id``) because ``gdpr_erasure_service.erase_user``'s own
    record did too, at the time; that made "which erasures touched user X" and
    "which erasures did admin Y run" each see only two of the three records in a
    sequence — and for ``erase_org_member_data``/``erase_organization`` (whose own
    records have always kept the actor in ``user_id``) NEITHER query could see this
    function's bracketing pair at all, because they disagreed with those two sites
    from the start. The decision (recorded on #828, closing out the finding from
    the #826/#827 gate-integrity pass): both parties get a first-class, indexed
    field on every ``ADMIN_USER_DELETE`` record — ``user_id`` for the actor
    (``None`` for a system actor, e.g. the reconciliation sweep retrying a deferred
    entry — never backfilled with the subject or a placeholder), ``target_user_id``
    for the subject. Query by either field and every record in a sequence agrees.
    There is no ``target_username``: the ledger deliberately holds no free-text PII
    to put there (see this module's docstring), so the subject is named by id only.
    """
    try:
        audit_logger.log(
            event_type=AuditEventType.ADMIN_USER_DELETE,
            outcome=outcome,
            user_id=entry.actor_user_id,
            target_user_id=entry.subject_user_id,
            organization_id=entry.subject_organization_id,
            details={
                "action": action,
                "ledger_uuid": str(entry.uuid),
                "subject_type": entry.subject_type,
                "subject_user_uuid": str(entry.subject_user_uuid)
                if entry.subject_user_uuid
                else None,
                "subject_organization_id": entry.subject_organization_id,
                "status": entry.status,
                "actor_kind": entry.actor_kind,
                "attempts": entry.attempts,
                "sla_due_at": entry.sla_due_at.isoformat() if entry.sla_due_at else None,
                **(extra or {}),
            },
        )
    except Exception:  # audit must never break the erasure; the sink is arbitrary
        logger.exception("Erasure ledger audit event failed")

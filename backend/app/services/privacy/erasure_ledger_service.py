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

The journal, and why the ledger cannot only be a table
------------------------------------------------------
``erasure_ledger`` lives in Postgres, so **restoring a dump taken before an erasure
destroys the record of that erasure along with the erasure itself**. A ledger that a
restore can roll back cannot be the thing that detects a restore rolling data back —
it would have to survive its own failure mode.

So every entry is also appended to a line-delimited journal on the data volume
(:func:`journal_path`), which is outside the database and therefore outside the dump.
:func:`restore_from_journal` re-creates any journalled entry the database no longer
has, as ``pending``, and the reconciliation sweep then re-runs the idempotent erasure.
That is the path that makes "the restore consults the ledger" true.

Its limits, stated rather than implied: the journal is one file on one volume. Losing
that volume, or restoring it from the same point in time as the database, loses the
same information. Replicating it off-host is deployment configuration, not code — the
audit stream (stdout / OpenSearch) is the second copy that already leaves the host.

``ERASURE_JOURNAL_BACKEND=object_storage`` writes the journal to the media bucket
instead (one object per entry under ``ERASURE_JOURNAL_OBJECT_PREFIX``), for deployments
whose containers have no durable writable volume. Object storage has no append, so each
entry is its own object, named by the entry's uuid; :func:`restore_from_journal` lists
the prefix and fetches only entries the database does not already know. The records
are the same surrogate-key-only dicts in both backends.
"""

from __future__ import annotations

import io
import json
import logging
import uuid as uuid_pkg
from collections.abc import Iterator
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from pathlib import Path
from typing import Any

from minio.error import MinioException
from sqlalchemy import ColumnElement
from sqlalchemy import Select
from sqlalchemy import and_
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session
from urllib3.exceptions import HTTPError as Urllib3HTTPError

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.models.erasure import ErasureLedgerEntry

logger = logging.getLogger(__name__)

#: What the journal's two backends raise: a filesystem (``OSError``) or the MinIO client
#: (``MinioException`` for S3 error responses, urllib3's ``HTTPError`` for a connection that
#: never got a response).
_JOURNAL_IO_ERRORS = (OSError, MinioException, Urllib3HTTPError)

#: GDPR Art. 12(3): erasure must complete within one month of the request. Lives here
#: rather than in ``gdpr_erasure_service`` so the value that stamps ``sla_due_at`` and
#: the value reported to the caller cannot drift apart.
ERASURE_SLA_DAYS = 30

#: Journal filename under ``DATA_DIR``. Append-only, one JSON object per line.
JOURNAL_RELATIVE_PATH = Path("gdpr") / "erasure-journal.jsonl"


def journal_path() -> Path:
    """Absolute path of the out-of-database erasure journal.

    Resolved through ``settings`` on every call rather than at import, so a test can
    point ``DATA_DIR`` somewhere disposable without the module having already frozen it.
    """
    from app.core.config import settings

    return Path(settings.DATA_DIR) / JOURNAL_RELATIVE_PATH


def _journal_record(entry: ErasureLedgerEntry) -> dict[str, Any]:
    """The journal line for an entry — surrogate keys and numbers only.

    Same rule as the table: no email, no filename, no error text. What is here is
    exactly what :func:`restore_from_journal` needs to re-open the entry, and nothing
    that would make the journal a copy of the data the erasure destroyed.
    """
    return {
        "uuid": str(entry.uuid),
        "subject_type": entry.subject_type,
        "subject_user_id": entry.subject_user_id,
        "subject_user_uuid": str(entry.subject_user_uuid) if entry.subject_user_uuid else None,
        "subject_organization_id": entry.subject_organization_id,
        "subject_organization_uuid": (
            str(entry.subject_organization_uuid) if entry.subject_organization_uuid else None
        ),
        "subject_file_uuid": str(entry.subject_file_uuid) if entry.subject_file_uuid else None,
        "status": entry.status,
        "actor_kind": entry.actor_kind,
        "requested_at": entry.requested_at.isoformat() if entry.requested_at else None,
        "sla_due_at": entry.sla_due_at.isoformat() if entry.sla_due_at else None,
        # A self-service request's grace semantics, so a restore re-opens it as a request
        # (or as cancelled) and never as an immediate erasure. Null for every other entry.
        "deferred_reason": entry.deferred_reason,
        "scheduled_for": entry.scheduled_for.isoformat() if entry.scheduled_for else None,
        "cancelled_at": entry.cancelled_at.isoformat() if entry.cancelled_at else None,
        "request_digest": entry.request_digest,
    }


#: Receipt lines go beside the entries in the file journal (``kind: "receipt"``) and under this
#: sub-prefix in object storage, where the entry listing skips them.
RECEIPT_JOURNAL_DIR = "receipts/"


def _journal_backend() -> str:
    from app.core.config import settings

    return str(settings.ERASURE_JOURNAL_BACKEND)


def journal_object_name(entry_uuid: str) -> str:
    """Object key of one journal entry when the journal is in object storage."""
    from app.core.config import settings

    return f"{settings.ERASURE_JOURNAL_OBJECT_PREFIX.rstrip('/')}/{entry_uuid}.json"


def _journal_storage() -> tuple[Any, str]:
    """The object-storage client and bucket the journal uses (the media bucket)."""
    from app.core.config import settings
    from app.services.storage.minio_service import minio_client

    return minio_client, settings.MEDIA_BUCKET_NAME


def _append_journal(entry: ErasureLedgerEntry) -> None:
    """Append one entry to the journal. Never raises.

    An unwritable journal must not abort an erasure — the deletion is the legally
    binding act — but it is logged at ERROR, because an erasure with no journal line is
    one a backup restore can silently undo.
    """
    record = _journal_record(entry)
    try:
        if _journal_backend() == "object_storage":
            client, bucket = _journal_storage()
            body = json.dumps(record, separators=(",", ":")).encode("utf-8")
            client.put_object(
                bucket_name=bucket,
                object_name=journal_object_name(record["uuid"]),
                data=io.BytesIO(body),
                length=len(body),
                content_type="application/json",
            )
            return
        path = journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, separators=(",", ":")) + "\n")
    except (*_JOURNAL_IO_ERRORS, TypeError, ValueError) as e:
        logger.exception(
            "Erasure journal append FAILED for entry %s: %s — a restore of an older "
            "database would silently undo this erasure",
            entry.uuid,
            e,
        )


def _file_journal_records() -> Iterator[dict[str, Any]] | None:
    """Parsed lines of the on-disk journal; None when it cannot be read at all."""
    path = journal_path()
    if not path.exists():
        return iter(())
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, ValueError) as e:
        logger.exception("Erasure journal unreadable at %s: %s", path, e)
        return None

    def _parse() -> Iterator[dict[str, Any]]:
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except ValueError:
                logger.warning("Skipping unparseable erasure journal line")

    return _parse()


def _object_journal_records(known: set[str]) -> Iterator[dict[str, Any]] | None:
    """Journal entries in object storage that the database does not already know.

    The object key carries the entry's uuid, so an entry the database still has costs a
    LIST line and no GET — this runs on every reconciliation tick.
    """
    from app.core.config import settings

    client, bucket = _journal_storage()
    prefix = settings.ERASURE_JOURNAL_OBJECT_PREFIX.rstrip("/") + "/"
    try:
        names = [
            str(obj.object_name)
            for obj in client.list_objects(bucket, prefix=prefix, recursive=True)
            if obj.object_name
            and str(obj.object_name).endswith(".json")
            and not str(obj.object_name).startswith(prefix + RECEIPT_JOURNAL_DIR)
        ]
    except _JOURNAL_IO_ERRORS as e:
        logger.exception("Erasure journal unreadable at %s/%s: %s", bucket, prefix, e)
        return None

    def _fetch() -> Iterator[dict[str, Any]]:
        for name in names:
            if name[len(prefix) : -len(".json")] in known:
                continue
            response = None
            try:
                response = client.get_object(bucket, name)
                yield json.loads(response.read().decode("utf-8"))
            except (*_JOURNAL_IO_ERRORS, ValueError) as e:  # one bad object must not stop the rest
                logger.warning(
                    "Skipping unreadable erasure journal object %s: %s", name, e, exc_info=True
                )
            finally:
                if response is not None:
                    response.close()
                    response.release_conn()

    return _fetch()


def append_receipt_line(entry: ErasureLedgerEntry, receipt: Any) -> None:
    """Journal a receipt: ids, the outcome and the digest, nothing a restore would act on.

    ``restore_from_journal`` skips these lines (``kind == "receipt"``). Never raises.
    """
    record = {
        "kind": "receipt",
        "uuid": str(entry.uuid),
        "receipt_uuid": str(receipt.uuid),
        "phase": receipt.phase,
        "outcome": receipt.outcome,
        "digest": receipt.digest,
        "inventory_version": receipt.inventory_version,
    }
    try:
        body = json.dumps(record, separators=(",", ":"))
        if _journal_backend() == "object_storage":
            from app.core.config import settings

            client, bucket = _journal_storage()
            data = body.encode("utf-8")
            name = (
                f"{settings.ERASURE_JOURNAL_OBJECT_PREFIX.rstrip('/')}/{RECEIPT_JOURNAL_DIR}"
                f"{receipt.uuid}.json"
            )
            client.put_object(
                bucket_name=bucket,
                object_name=name,
                data=io.BytesIO(data),
                length=len(data),
                content_type="application/json",
            )
            return
        path = journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(body + "\n")
    except (*_JOURNAL_IO_ERRORS, TypeError, ValueError) as e:
        logger.exception("Erasure receipt journal append FAILED for %s: %s", entry.uuid, e)


def reopen_entry(db: Session, entry: ErasureLedgerEntry) -> None:
    """Re-open a completed entry whose delayed receipt found a leftover, so the sweep retries.
    Never raises."""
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
    object_backend = _journal_backend() == "object_storage"
    if not object_backend and not journal_path().exists():
        return 0

    known = {
        str(u)
        for (u,) in db.query(ErasureLedgerEntry.uuid).all()  # one column, not whole rows
    }
    records = _object_journal_records(known) if object_backend else _file_journal_records()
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
        subject_type: One of ``models.erasure.SUBJECT_TYPES``.
        subject_user_id / subject_user_uuid: The data subject's surrogate keys. Both,
            because a restored dump resets the id sequence and a later account can be
            issued an id this subject once held.
        subject_organization_id / subject_organization_uuid: The tenant's, for the org
            and org-member scopes.
        actor_kind: One of ``models.erasure.ACTOR_KINDS`` — a category, so the entry
            stays meaningful after the actor's own account is deleted.
        actor_user_id: The acting staff member, when there is one.
        status / deferred_reason / scheduled_for / request_digest / requested_at / entry_uuid:
            Only a self-service request sets these (``deferred`` / ``grace_period`` and its
            schedule; the uuid is chosen up front so the digest can cover it). The defaults are
            the operator path, unchanged.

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

    _append_journal(entry)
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


#: Ledger actor kinds of an administrator's account removal (issue #1104).
ADMIN_ACTOR_KINDS = ("super_admin", "org_admin")


def owners_pending_removal() -> Select[Any]:
    """``SELECT user_id`` of accounts whose administrator removal waits out its grace period.

    The sharing resolvers use it so a removed member's files stay unreachable by others.
    """
    return select(ErasureLedgerEntry.subject_user_id).where(
        ErasureLedgerEntry.subject_type == "user",
        ErasureLedgerEntry.status == "deferred",
        ErasureLedgerEntry.deferred_reason == "grace_period",
        ErasureLedgerEntry.actor_kind.in_(ADMIN_ACTOR_KINDS),
        ErasureLedgerEntry.subject_user_id.is_not(None),
    )


def _is_open_grace() -> ColumnElement[bool]:
    return and_(
        ErasureLedgerEntry.status == "deferred",
        ErasureLedgerEntry.deferred_reason == "grace_period",
    )


def open_entries(db: Session, *, limit: int) -> list[ErasureLedgerEntry]:
    """Entries the reconciliation sweep still owes work on, oldest request first.

    Everything that is not finished: ``pending`` (including the row a crashed worker
    left behind), ``deferred`` (a legal hold or a store outage), and ``failed``. Excluded:
    ``cancelled`` (withdrawn) and ``deferred`` / ``grace_period`` (a self-service request,
    which :func:`due_grace_entries` hands to the executor once ``scheduled_for`` passes, and
    which must NEVER be retried as an ordinary deferral before then).
    """
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.status.notin_(("complete", "cancelled")),
            ~_is_open_grace(),
        )
        .order_by(ErasureLedgerEntry.requested_at.asc(), ErasureLedgerEntry.id.asc())
        .limit(limit)
        .all()
    )


def due_grace_entries(
    db: Session, *, limit: int, now: datetime | None = None
) -> list[ErasureLedgerEntry]:
    """Self-service requests whose grace period has run out, soonest first."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(_is_open_grace(), ErasureLedgerEntry.scheduled_for <= (now or datetime.now(UTC)))
        .order_by(ErasureLedgerEntry.scheduled_for.asc(), ErasureLedgerEntry.id.asc())
        .limit(limit)
        .all()
    )


def completed_entries(db: Session, *, limit: int) -> list[ErasureLedgerEntry]:
    """Finished entries, newest first — the sweep's resurrection-check population."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(ErasureLedgerEntry.status == "complete")
        .order_by(ErasureLedgerEntry.completed_at.desc().nullslast(), ErasureLedgerEntry.id.desc())
        .limit(limit)
        .all()
    )


def index_check_entries(db: Session, *, limit: int) -> list[ErasureLedgerEntry]:
    """Completed entries for the index-level check, least recently checked first."""
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.status == "complete",
            ErasureLedgerEntry.subject_type.in_(("user", "organization", "org_member")),
        )
        .order_by(
            ErasureLedgerEntry.index_checked_at.asc().nullsfirst(),
            ErasureLedgerEntry.id.asc(),
        )
        .limit(limit)
        .all()
    )


def overdue_entries(db: Session, *, now: datetime | None = None) -> list[ErasureLedgerEntry]:
    """Open entries past their Art. 12(3) one-month deadline.

    The SLA was previously a constant echoed into an API response and measured by
    nothing. This is the measurement. A ``cancelled`` request is not open.
    """
    cutoff = now or datetime.now(UTC)
    return (
        db.query(ErasureLedgerEntry)
        .filter(
            ErasureLedgerEntry.status.notin_(("complete", "cancelled")),
            ErasureLedgerEntry.sla_due_at < cutoff,
        )
        .order_by(ErasureLedgerEntry.sla_due_at.asc())
        .all()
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
    _append_journal(entry)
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
    _append_journal(entry)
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

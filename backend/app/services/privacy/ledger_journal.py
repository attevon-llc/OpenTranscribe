"""The erasure ledger's journal outside the database (GDPR Art. 17 / Art. 30, issue #442).

``erasure_ledger`` lives in Postgres, so **restoring a dump taken before an erasure
destroys the record of that erasure along with the erasure itself**. A ledger that a
restore can roll back cannot be the thing that detects a restore rolling data back —
it would have to survive its own failure mode.

So every entry is also appended to a line-delimited journal on the data volume
(:func:`journal_path`), which is outside the database and therefore outside the dump.
:func:`app.services.privacy.ledger.restore_from_journal` re-creates any journalled entry the
database no longer has, as ``pending``, and the reconciliation sweep then re-runs the idempotent erasure.
That is the path that makes "the restore consults the ledger" true.

Its limits, stated rather than implied: the journal is one file on one volume. Losing
that volume, or restoring it from the same point in time as the database, loses the
same information. Replicating it off-host is deployment configuration, not code — the
audit stream (stdout / OpenSearch) is the second copy that already leaves the host.

``ERASURE_JOURNAL_BACKEND=object_storage`` writes the journal to the media bucket
instead (one object per entry under ``ERASURE_JOURNAL_OBJECT_PREFIX``), for deployments
whose containers have no durable writable volume. Object storage has no append, so each
entry is its own object, named by the entry's uuid; the restore lists
the prefix and fetches only entries the database does not already know. The records
are the same surrogate-key-only dicts in both backends.

Same rule as the table (:mod:`app.services.privacy.ledger`): a journal line holds surrogate
keys and numbers only, never an email, a filename or error text.
"""

from __future__ import annotations

import io
import json
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from minio.error import MinioException
from urllib3.exceptions import HTTPError as Urllib3HTTPError

from app.models.erasure import ErasureLedgerEntry

logger = logging.getLogger(__name__)

#: What the journal's two backends raise: a filesystem (``OSError``) or the MinIO client
#: (``MinioException`` for S3 error responses, urllib3's ``HTTPError`` for a connection that
#: never got a response).
_JOURNAL_IO_ERRORS = (OSError, MinioException, Urllib3HTTPError)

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


def journal_backend() -> str:
    """The configured journal backend: ``file`` or ``object_storage``."""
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


def append_journal(entry: ErasureLedgerEntry) -> None:
    """Append one entry to the journal. Never raises.

    An unwritable journal must not abort an erasure — the deletion is the legally
    binding act — but it is logged at ERROR, because an erasure with no journal line is
    one a backup restore can silently undo.
    """
    record = _journal_record(entry)
    try:
        if journal_backend() == "object_storage":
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


def file_journal_records() -> Iterator[dict[str, Any]] | None:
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


def object_journal_records(known: set[str]) -> Iterator[dict[str, Any]] | None:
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
        if journal_backend() == "object_storage":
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

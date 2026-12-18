"""Characterisation of what the erasure ledger writes outside the database.

The journal line, the receipt line and the audit event are the copies of an Art. 17 record
that survive a restore of an older dump, and a restore reads them back. Their exact shape is
pinned here, key by key and value by value, so splitting the ledger module by concern cannot
change a byte of them. No database: the entry is built in memory.
"""

from __future__ import annotations

import json
import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from app.auth.audit_events import AuditEventType
from app.auth.audit_events import AuditOutcome
from app.models.erasure import ErasureLedgerEntry
from app.services.privacy import ledger
from app.services.privacy import ledger_journal

ENTRY_UUID = uuid_pkg.UUID("11111111-1111-4111-8111-111111111111")
USER_UUID = uuid_pkg.UUID("22222222-2222-4222-8222-222222222222")
ORG_UUID = uuid_pkg.UUID("33333333-3333-4333-8333-333333333333")
FILE_UUID = uuid_pkg.UUID("44444444-4444-4444-8444-444444444444")
REQUESTED = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
DUE = datetime(2026, 2, 1, 3, 4, 5, tzinfo=UTC)
SCHEDULED = datetime(2026, 1, 9, 3, 4, 5, tzinfo=UTC)
CANCELLED = datetime(2026, 1, 5, 3, 4, 5, tzinfo=UTC)
DIGEST = "a" * 64


class _RecordingAuditLogger:
    """Keeps every event it is given, as the keyword arguments of ``log``."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def log(self, **kwargs: Any) -> None:
        self.events.append(kwargs)


def _entry() -> ErasureLedgerEntry:
    return ErasureLedgerEntry(
        uuid=ENTRY_UUID,
        subject_type="user",
        subject_user_id=7,
        subject_user_uuid=USER_UUID,
        subject_organization_id=9,
        subject_organization_uuid=ORG_UUID,
        subject_file_uuid=FILE_UUID,
        status="deferred",
        actor_kind="self",
        actor_user_id=5,
        attempts=2,
        requested_at=REQUESTED,
        sla_due_at=DUE,
        deferred_reason="grace_period",
        scheduled_for=SCHEDULED,
        cancelled_at=CANCELLED,
        request_digest=DIGEST,
    )


def test_journal_record_is_exactly_the_surrogate_keys_a_restore_needs():
    assert ledger_journal._journal_record(_entry()) == {
        "uuid": str(ENTRY_UUID),
        "subject_type": "user",
        "subject_user_id": 7,
        "subject_user_uuid": str(USER_UUID),
        "subject_organization_id": 9,
        "subject_organization_uuid": str(ORG_UUID),
        "subject_file_uuid": str(FILE_UUID),
        "status": "deferred",
        "actor_kind": "self",
        "requested_at": REQUESTED.isoformat(),
        "sla_due_at": DUE.isoformat(),
        "deferred_reason": "grace_period",
        "scheduled_for": SCHEDULED.isoformat(),
        "cancelled_at": CANCELLED.isoformat(),
        "request_digest": DIGEST,
    }


def test_journal_record_of_a_bare_entry_keeps_every_key_as_none():
    bare = ErasureLedgerEntry(uuid=ENTRY_UUID, subject_type="organization", status="pending")
    record = ledger_journal._journal_record(bare)
    assert record["uuid"] == str(ENTRY_UUID)
    assert {k for k, v in record.items() if v is None} == {
        "subject_user_id",
        "subject_user_uuid",
        "subject_organization_id",
        "subject_organization_uuid",
        "subject_file_uuid",
        "actor_kind",
        "requested_at",
        "sla_due_at",
        "deferred_reason",
        "scheduled_for",
        "cancelled_at",
        "request_digest",
    }


def test_file_journal_line_and_receipt_line_bytes(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    monkeypatch.setattr(settings, "ERASURE_JOURNAL_BACKEND", "file")
    entry = _entry()
    receipt = SimpleNamespace(
        uuid=uuid_pkg.UUID("55555555-5555-4555-8555-555555555555"),
        phase="final",
        outcome="clean",
        digest="b" * 64,
        inventory_version=3,
    )

    ledger_journal.append_journal(entry)
    ledger_journal.append_receipt_line(entry, receipt)

    path = tmp_path / "gdpr" / "erasure-journal.jsonl"
    assert ledger_journal.journal_path() == path
    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines == [
        json.dumps(ledger_journal._journal_record(entry), separators=(",", ":")),
        json.dumps(
            {
                "kind": "receipt",
                "uuid": str(ENTRY_UUID),
                "receipt_uuid": "55555555-5555-4555-8555-555555555555",
                "phase": "final",
                "outcome": "clean",
                "digest": "b" * 64,
                "inventory_version": 3,
            },
            separators=(",", ":"),
        ),
    ]


def test_object_journal_names(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "ERASURE_JOURNAL_OBJECT_PREFIX", "gdpr/journal/")
    assert ledger_journal.journal_object_name("abc") == "gdpr/journal/abc.json"
    assert ledger_journal.RECEIPT_JOURNAL_DIR == "receipts/"


def test_audit_event_carries_actor_subject_and_surrogate_keys_only(monkeypatch):
    sink = _RecordingAuditLogger()
    monkeypatch.setattr(ledger, "audit_logger", sink)

    ledger._audit(
        _entry(),
        action="gdpr_erasure_requested",
        outcome=AuditOutcome.SUCCESS,
        extra={"store_key": "speakers"},
    )

    assert sink.events == [
        {
            "event_type": AuditEventType.ADMIN_USER_DELETE,
            "outcome": AuditOutcome.SUCCESS,
            "user_id": 5,
            "target_user_id": 7,
            "organization_id": 9,
            "details": {
                "action": "gdpr_erasure_requested",
                "ledger_uuid": str(ENTRY_UUID),
                "subject_type": "user",
                "subject_user_uuid": str(USER_UUID),
                "subject_organization_id": 9,
                "status": "deferred",
                "actor_kind": "self",
                "attempts": 2,
                "sla_due_at": DUE.isoformat(),
                "store_key": "speakers",
            },
        }
    ]

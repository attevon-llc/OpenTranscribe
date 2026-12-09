"""SQL that resolves what a data subject request points at (issue #1132).

Two jobs, both repository reads: checking that an export, an erasure ledger entry or a consent
record belongs to a request's subject before it is linked (each by its public uuid, a unique
index), and reading the linked objects of a whole page of requests in one query per kind so a
list never costs a query per row. Helpers never commit.
"""

from __future__ import annotations

import uuid as uuid_pkg
from collections.abc import Sequence
from dataclasses import dataclass
from dataclasses import field
from typing import TYPE_CHECKING

from sqlalchemy import select

from app.models.data_subject_request import DataSubjectRequest
from app.models.erasure import ErasureLedgerEntry
from app.models.media import MediaFile
from app.models.privacy_export import PrivacyExport
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.models.voiceprint_consent_record import VoiceprintConsentRecord

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


def export_owner(db: Session, export_uuid: uuid_pkg.UUID) -> tuple[int, int, int | None] | None:
    """``(export id, owner user id, organization id)`` of an export, or None."""
    row = db.execute(
        select(PrivacyExport.id, PrivacyExport.user_id, PrivacyExport.organization_id).where(
            PrivacyExport.uuid == export_uuid
        )
    ).first()
    return (int(row[0]), int(row[1]), row[2]) if row else None


def ledger_subject(
    db: Session, ledger_uuid: uuid_pkg.UUID
) -> tuple[int, uuid_pkg.UUID | None] | None:
    """``(ledger id, subject user uuid)`` of an erasure ledger entry, or None."""
    row = db.execute(
        select(ErasureLedgerEntry.id, ErasureLedgerEntry.subject_user_uuid).where(
            ErasureLedgerEntry.uuid == ledger_uuid
        )
    ).first()
    return (int(row[0]), row[1]) if row else None


def consent_record_owner(db: Session, record_uuid: uuid_pkg.UUID) -> tuple[int, int | None] | None:
    """``(record id, user id of the profile's or file's owner)`` of a consent record, or None.

    The owner is read from the live profile or file; a record whose subject is gone has none.
    """
    row = db.execute(
        select(
            VoiceprintConsentRecord.id,
            SpeakerProfile.user_id,
            MediaFile.user_id,
        )
        .outerjoin(SpeakerProfile, SpeakerProfile.id == VoiceprintConsentRecord.speaker_profile_id)
        .outerjoin(MediaFile, MediaFile.id == VoiceprintConsentRecord.media_file_id)
        .where(VoiceprintConsentRecord.uuid == record_uuid)
    ).first()
    if row is None:
        return None
    owner = row[1] if row[1] is not None else row[2]
    return int(row[0]), (int(owner) if owner is not None else None)


@dataclass
class RequestLinks:
    """The objects a page of requests refers to, keyed by their internal ids."""

    exports: dict[int, PrivacyExport] = field(default_factory=dict)
    ledgers: dict[int, uuid_pkg.UUID] = field(default_factory=dict)
    records: dict[int, uuid_pkg.UUID] = field(default_factory=dict)
    profiles: dict[int, uuid_pkg.UUID] = field(default_factory=dict)
    users: dict[int, uuid_pkg.UUID] = field(default_factory=dict)


def links_for(db: Session, requests: Sequence[DataSubjectRequest]) -> RequestLinks:
    """Everything the page's requests link to: at most five queries, whatever the page size."""
    out = RequestLinks()

    def ids(attr: str) -> list[int]:
        return sorted({int(v) for r in requests if (v := getattr(r, attr)) is not None})

    if export_ids := ids("privacy_export_id"):
        out.exports = {
            int(e.id): e
            for e in db.execute(
                select(PrivacyExport).where(PrivacyExport.id.in_(export_ids))
            ).scalars()
        }
    if ledger_ids := ids("erasure_ledger_id"):
        out.ledgers = {
            int(i): u
            for i, u in db.execute(
                select(ErasureLedgerEntry.id, ErasureLedgerEntry.uuid).where(
                    ErasureLedgerEntry.id.in_(ledger_ids)
                )
            )
        }
    if record_ids := ids("consent_record_id"):
        out.records = {
            int(i): u
            for i, u in db.execute(
                select(VoiceprintConsentRecord.id, VoiceprintConsentRecord.uuid).where(
                    VoiceprintConsentRecord.id.in_(record_ids)
                )
            )
        }
    if profile_ids := ids("speaker_profile_id"):
        out.profiles = {
            int(i): u
            for i, u in db.execute(
                select(SpeakerProfile.id, SpeakerProfile.uuid).where(
                    SpeakerProfile.id.in_(profile_ids)
                )
            )
        }
    handler_ids = sorted(set(ids("handled_by_user_id")) | set(ids("requested_by_user_id")))
    if handler_ids:
        out.users = {
            int(i): u
            for i, u in db.execute(select(User.id, User.uuid).where(User.id.in_(handler_ids)))
        }
    return out

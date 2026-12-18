"""SQL over the voiceprint consent record and the profile's consent state (v498, issue #1132).

The repository layer: every statement over ``voiceprint_consent_record`` and over
``speaker_profile.consent_state`` / ``consent_record_id`` / ``restricted_at`` lives here. Helpers
never commit; the caller's transaction writes the state and its record together (plan D2). Every
list is keyset-paged newest first on an index named in its docstring; the plans are pinned by
``tests/unit/privacy/test_privacy_rights_query_plans.py``.
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING
from typing import Any

from sqlalchemy import Row
from sqlalchemy import and_
from sqlalchemy import delete
from sqlalchemy import func
from sqlalchemy import literal
from sqlalchemy import select
from sqlalchemy import text
from sqlalchemy import union_all
from sqlalchemy import update

from app.models.media import MediaFile
from app.models.speaker import SpeakerProfile
from app.models.user import User
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.access.permission_service import org_scope_pred
from app.services.files.file_availability import available_pred

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

_R = VoiceprintConsentRecord
#: ``SET LOCAL`` of the guard's sweep switch (``RETENTION_SWEEP_SWITCH``; a test pins them equal).
_SWEEP_ON = "SET LOCAL opentranscribe.consent_retention_sweep = 'on'"
_P = SpeakerProfile


def insert_record(db: Session, **fields: Any) -> VoiceprintConsentRecord:
    """Add one record (flushed, so ``id`` and ``uuid`` are set); the caller commits."""
    record = VoiceprintConsentRecord(**fields)
    db.add(record)
    db.flush()
    return record


def set_profile_consent(db: Session, profile_id: int, state: str, record_id: int | None) -> None:
    """Set a profile's consent state and its current record (primary key)."""
    db.execute(
        update(_P)
        .where(_P.id == profile_id)
        .values(consent_state=state, consent_record_id=record_id)
        .execution_options(synchronize_session=False)
    )


def set_profile_restricted(db: Session, profile_id: int, restricted: bool) -> datetime | None:
    """Restrict (Art. 18) or lift it; returns the new ``restricted_at``. A repeat keeps the time."""
    value = func.coalesce(_P.restricted_at, func.now()) if restricted else None
    return db.execute(
        update(_P)
        .where(_P.id == profile_id)
        .values(restricted_at=value)
        .returning(_P.restricted_at)
        .execution_options(synchronize_session=False)
    ).scalar_one_or_none()


def latest_for_profile(db: Session, profile_id: int) -> VoiceprintConsentRecord | None:
    """The newest record of a profile (``ix_vcr_profile_recorded``)."""
    return db.execute(
        select(_R).where(_R.speaker_profile_id == profile_id).order_by(_R.id.desc()).limit(1)
    ).scalar_one_or_none()


def records_for_profile_page(
    db: Session, profile_id: int, after_id: int | None, limit: int
) -> list[VoiceprintConsentRecord]:
    """A page of a profile's records, newest first (``ix_vcr_profile_recorded``)."""
    stmt = select(_R).where(_R.speaker_profile_id == profile_id)
    if after_id is not None:
        stmt = stmt.where(_R.id < after_id)
    return list(db.execute(stmt.order_by(_R.id.desc()).limit(limit)).scalars())


def profiles_by_state_page(
    db: Session,
    *,
    organization_id: int | None,
    state: str | None,
    after_id: int | None,
    limit: int,
    owner_user_id: int | None = None,
    tenant_scoped: bool = False,
) -> list[Row[Any]]:
    """A page of profiles with their consent state and current record, newest first.

    ``organization_id`` None means every tenant (the single-tenant administrator's list); an id
    limits the page to that organization. ``tenant_scoped`` makes it the tenant gate instead
    (``org_scope_pred``): None is then the personal workspace, never every tenant.
    ``owner_user_id`` limits it to one person's profiles (their own summary;
    ``uq_speaker_profile_user_tenant_name`` leads with ``user_id``). Rows: ``id, uuid, name,
    organization_id, owner_uuid, consent_state, restricted_at, purpose, notice_key,
    notice_version, recorded_at``. Index: the primary key (or
    ``ix_speaker_profile_consent_state_id`` with a state, ``ix_speaker_profile_organization_id``
    with an organization); the record and the owner are primary-key joins.
    """
    stmt = (
        select(
            _P.id,
            _P.uuid,
            _P.name,
            _P.organization_id,
            User.uuid.label("owner_uuid"),
            _P.consent_state,
            _P.restricted_at,
            _R.purpose,
            _R.notice_key,
            _R.notice_version,
            _R.recorded_at,
        )
        .join(User, User.id == _P.user_id)
        .outerjoin(_R, _R.id == _P.consent_record_id)
    )
    if tenant_scoped:
        stmt = stmt.where(org_scope_pred(_P.organization_id, organization_id))
    elif organization_id is not None:
        stmt = stmt.where(_P.organization_id == organization_id)
    if owner_user_id is not None:
        stmt = stmt.where(_P.user_id == owner_user_id)
    if state is not None:
        stmt = stmt.where(_P.consent_state == state)
    if after_id is not None:
        stmt = stmt.where(_P.id < after_id)
    return list(db.execute(stmt.order_by(_P.id.desc()).limit(limit)).all())


def consent_counts_for_owner(
    db: Session, user_id: int, organization_id: int | None
) -> dict[str, dict[str, int]]:
    """Counts by consent state of the owner's profiles and files in one tenant (one query).

    Profiles use ``uq_speaker_profile_user_tenant_name`` (``user_id, COALESCE(organization_id,
    0)``); files the owner's ``media_file`` index, counting only the files the owner can see
    (``file_availability.available_pred``: not trashed, not quarantined). Returns
    ``{"profiles": {...}, "files": {...}}``.
    """
    tenant = func.coalesce(literal(organization_id), 0)
    profiles = (
        select(literal("profiles").label("kind"), _P.consent_state.label("state"), func.count())
        .where(_P.user_id == user_id, func.coalesce(_P.organization_id, 0) == tenant)
        .group_by(_P.consent_state)
    )
    files = (
        select(
            literal("files").label("kind"),
            MediaFile.voiceprint_consent.label("state"),
            func.count(),
        )
        .where(
            MediaFile.user_id == user_id,
            func.coalesce(MediaFile.organization_id, 0) == tenant,
            available_pred(),
        )
        .group_by(MediaFile.voiceprint_consent)
    )
    counts: dict[str, dict[str, int]] = {"profiles": {}, "files": {}}
    for kind, state, n in db.execute(union_all(profiles, files)).all():
        counts[str(kind)][str(state)] = int(n)
    return counts


def expired_records_batch(db: Session, now: datetime, limit: int) -> list[int]:
    """Ids of records past ``retain_until`` (``ix_vcr_retain_until``), oldest first."""
    return list(
        db.execute(
            select(_R.id)
            .where(_R.retain_until.is_not(None), _R.retain_until < now)
            .order_by(_R.retain_until, _R.id)
            .limit(limit)
        ).scalars()
    )


def delete_expired_records(db: Session, ids: list[int]) -> int:
    """Delete expired records, in the caller's transaction; returns the number deleted.

    Sets the guard's switch ``SET LOCAL`` first (the guard refuses any other delete, and still
    refuses a row whose ``retain_until`` has not passed).
    """
    if not ids:
        return 0
    db.execute(text(_SWEEP_ON))
    result = db.execute(
        delete(_R)
        .where(and_(_R.id.in_(ids), _R.retain_until < func.now()))
        .execution_options(synchronize_session=False)
    )
    return int(getattr(result, "rowcount", 0) or 0)

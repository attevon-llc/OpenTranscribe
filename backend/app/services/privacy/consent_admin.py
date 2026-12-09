"""What the consent routes return: a profile's consent and history, the lists, the summary (#1132).

Reads only; the writes are ``consent_service``. Each function assembles a wire model from the
repository (``consent_record_queries``) and the notices in force, so the route stays a thin
handler. "Notice outdated" means the text the person agreed to has since changed (a newer version
is in force): the consent still stands, an administrator may want to ask again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING
from typing import Any

from app.core import constants
from app.core import privacy_defaults as d
from app.schemas.privacy_consent import ConsentRecordOut
from app.schemas.privacy_consent import ConsentStateCounts
from app.schemas.privacy_consent import MyConsentSummaryOut
from app.schemas.privacy_consent import ProfileConsentOut
from app.schemas.privacy_consent import ProfileConsentPage
from app.schemas.privacy_consent import ProfileConsentRow
from app.services.privacy import consent_record_queries as queries
from app.services.privacy.id_cursor import clamp_limit
from app.services.privacy.id_cursor import next_cursor
from app.services.privacy.notices import effective_notices
from app.services.privacy.settings_registry import read_privacy_settings

if TYPE_CHECKING:
    from sqlalchemy import Row
    from sqlalchemy.orm import Session

    from app.models.speaker import SpeakerProfile
    from app.models.voiceprint_consent_record import VoiceprintConsentRecord


def record_out(record: VoiceprintConsentRecord, viewer_id: int) -> ConsentRecordOut:
    """A record as the wire carries it (the viewer is allowed to read the evidence reference)."""
    return ConsentRecordOut.model_validate(record, from_attributes=True).model_copy(
        update={"recorded_by_me": record.recorded_by_user_id == viewer_id}
    )


def _versions_in_force(db: Session) -> dict[str, str]:
    return {n.key: n.version for n in effective_notices(db)}


def profile_consent_view(
    db: Session,
    profile: SpeakerProfile,
    viewer_id: int,
    *,
    after_id: int | None,
    limit: int | None,
) -> ProfileConsentOut:
    """A profile's consent state, its current record and a page of its history (newest first)."""
    settings = read_privacy_settings(db, profile.organization_id)
    size = clamp_limit(limit)
    page = queries.records_for_profile_page(db, int(profile.id), after_id, size)
    current = queries.latest_for_profile(db, int(profile.id)) if profile.consent_record_id else None
    in_force = _versions_in_force(db)
    outdated = (
        current is not None
        and current.notice_key is not None
        and in_force.get(current.notice_key) != current.notice_version
    )
    return ProfileConsentOut(
        profile_uuid=profile.uuid,
        state=profile.consent_state,
        restricted=profile.restricted_at is not None,
        restricted_at=profile.restricted_at,
        consent_required=bool(settings.get(d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY)),
        sharing_consent_required=bool(settings.get(d.PRIVACY_PROFILE_SHARING_CONSENT_REQUIRED_KEY)),
        notice_key=str(settings.get(d.PRIVACY_PROFILE_NOTICE_KEY_KEY)),
        notice_outdated=outdated,
        current_record=record_out(current, viewer_id) if current is not None else None,
        records=[record_out(r, viewer_id) for r in page],
        next_cursor=next_cursor([int(r.id) for r in page], size),
    )


def _page_of(rows: list[Row[Any]], in_force: dict[str, str], size: int) -> ProfileConsentPage:
    items = [
        ProfileConsentRow(
            profile_uuid=r.uuid,
            name=r.name,
            owner_uuid=r.owner_uuid,
            state=r.consent_state,
            restricted=r.restricted_at is not None,
            purpose=r.purpose,
            notice_key=r.notice_key,
            notice_version=r.notice_version,
            recorded_at=r.recorded_at,
            notice_outdated=r.notice_key is not None
            and in_force.get(r.notice_key) != r.notice_version,
        )
        for r in rows
    ]
    return ProfileConsentPage(items=items, next_cursor=next_cursor([int(r.id) for r in rows], size))


def consent_page(
    db: Session,
    *,
    organization_id: int | None,
    state: str | None,
    after_id: int | None,
    limit: int | None,
    owner_user_id: int | None = None,
) -> ProfileConsentPage:
    """A page of profiles with their consent in one organization (newest first)."""
    size = clamp_limit(limit)
    rows = queries.profiles_by_state_page(
        db,
        organization_id=organization_id,
        owner_user_id=owner_user_id,
        state=state,
        after_id=after_id,
        limit=size,
    )
    return _page_of(rows, _versions_in_force(db), size)


def consent_page_with_tenants(
    db: Session, *, state: str | None, after_id: int | None, limit: int | None
) -> tuple[ProfileConsentPage, list[int | None]]:
    """The platform administrator's page across every tenant, and the tenants it touched."""
    size = clamp_limit(limit)
    rows = queries.profiles_by_state_page(
        db, organization_id=None, state=state, after_id=after_id, limit=size
    )
    return _page_of(rows, _versions_in_force(db), size), [r.organization_id for r in rows]


def my_summary(
    db: Session,
    user_id: int,
    organization_id: int | None,
    *,
    after_id: int | None,
    limit: int | None,
) -> MyConsentSummaryOut:
    """Counts by consent state of the caller's own profiles and recordings, and a page of profiles."""
    counts = queries.consent_counts_for_owner(db, user_id, organization_id)
    settings = read_privacy_settings(db, organization_id)
    return MyConsentSummaryOut(
        profiles=ConsentStateCounts(**counts["profiles"]),
        files=ConsentStateCounts(**counts["files"]),
        consent_required=bool(settings.get(d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY)),
        upload_consent_required=bool(
            settings.get(constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY)
        ),
        upload_notice_key=str(settings.get(d.PRIVACY_UPLOAD_NOTICE_KEY_KEY)),
        profile_rows=consent_page(
            db,
            organization_id=organization_id,
            owner_user_id=user_id,
            state=None,
            after_id=after_id,
            limit=limit,
        ),
    )

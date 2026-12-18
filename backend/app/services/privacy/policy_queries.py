"""SQL behind the privacy policy decision (issues #1280, #1356): the stored layers and a file's state.

The repository layer of ``policy``: helpers take the session first, never commit and never catch
(the caller reads them inside a savepoint and denies on any error). Plans are pinned by
``tests/unit/privacy/test_privacy_sql_plans.py``.
"""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING
from typing import Any

from app.models.media import MediaFile
from app.models.organization_policy import OrganizationPolicy
from app.models.prompt import UserSetting
from app.models.speaker import SpeakerProfile
from app.models.system_settings import SystemSettings

if TYPE_CHECKING:
    from sqlalchemy import Row
    from sqlalchemy.orm import Session


def instance_switch_values(db: Session, keys: Collection[str]) -> dict[str, Any]:
    """``{key: stored value}`` of the instance switches that have a row (a NULL value stays None)."""
    return {
        str(r.key): r.value
        for r in db.query(SystemSettings.key, SystemSettings.value)
        .filter(SystemSettings.key.in_(keys))
        .all()
    }


def instance_setting_row(db: Session, key: str) -> Row[Any] | None:
    """``(value,)`` of one instance setting, or None when it has no row (``key`` is unique)."""
    return db.query(SystemSettings.value).filter(SystemSettings.key == key).first()


def organization_policy_flags(
    db: Session, organization_ids: Collection[int]
) -> dict[int, tuple[bool, bool]]:
    """``{organization id: (voiceprints on, gender on)}`` for the organizations with a policy row."""
    return {
        int(r[0]): (bool(r[1]), bool(r[2]))
        for r in db.query(
            OrganizationPolicy.organization_id,
            OrganizationPolicy.voiceprint_matching_enabled,
            OrganizationPolicy.gender_inference_enabled,
        )
        .filter(OrganizationPolicy.organization_id.in_(organization_ids))
        .all()
    }


def user_switch_values(
    db: Session, user_ids: Collection[int], keys: Collection[str]
) -> dict[int, dict[str, Any]]:
    """``{user id: {setting key: stored value}}`` of the per-user switches that have a row."""
    out: dict[int, dict[str, Any]] = {}
    for r in (
        db.query(UserSetting.user_id, UserSetting.setting_key, UserSetting.setting_value)
        .filter(UserSetting.user_id.in_(user_ids), UserSetting.setting_key.in_(keys))
        .all()
    ):
        out.setdefault(int(r.user_id), {})[str(r.setting_key)] = r.setting_value
    return out


def file_consent_state(db: Session, media_file_id: int) -> str | None:
    """A file's ``voiceprint_consent`` (primary key), or None for an unknown file."""
    state: str | None = (
        db.query(MediaFile.voiceprint_consent).filter(MediaFile.id == media_file_id).scalar()
    )
    return state


def file_owner_scope(db: Session, media_file_id: int) -> Row[Any] | None:
    """``(user_id, organization_id)`` of a file (primary key), or None."""
    return (
        db.query(MediaFile.user_id, MediaFile.organization_id)
        .filter(MediaFile.id == media_file_id)
        .first()
    )


def file_consent_states(db: Session, media_file_ids: Collection[int]) -> list[Row[Any]]:
    """``(id, voiceprint_consent)`` of the files asked about (primary keys); unknown ids are absent."""
    return (
        db.query(MediaFile.id, MediaFile.voiceprint_consent)
        .filter(MediaFile.id.in_(media_file_ids))
        .all()
    )


def profile_owner_rows(db: Session, profile_ids: Collection[int]) -> list[Row[Any]]:
    """``(id, user_id, organization_id)`` of the profiles asked about (primary keys)."""
    return (
        db.query(SpeakerProfile.id, SpeakerProfile.user_id, SpeakerProfile.organization_id)
        .filter(SpeakerProfile.id.in_(profile_ids))
        .all()
    )

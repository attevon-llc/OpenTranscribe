"""SQL of the file guard of a purge (:mod:`app.services.privacy.purge_file_guard`).

Which files are quarantined, which tenant-scope files a purge leaves alone, and the profile
predicate that keeps a protected voice. Takes the session first and never commits. Plans:
``tests/unit/privacy/test_purge_file_guard_plans.py``.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from sqlalchemy import exists
from sqlalchemy import func
from sqlalchemy import select

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.holds.hold_guard import held_pred
from app.services.privacy.purge_queries import id_in

if TYPE_CHECKING:
    from sqlalchemy import ColumnElement
    from sqlalchemy.orm import Session

    from app.services.privacy.purge_scope import PurgeScope


def quarantined_file_ids(db: Session, file_ids: Iterable[int]) -> set[int]:
    """The files among ``file_ids`` that are in quarantine (taken down)."""
    statement = select(MediaFile.id).where(
        id_in(MediaFile.id, file_ids), MediaFile.is_quarantined.is_(True)
    )
    return {int(row[0]) for row in db.execute(statement)}


def profile_keeps_protected_voice() -> ColumnElement[bool]:
    """EXISTS a speaker of a protected file linked to the enclosing query's ``SpeakerProfile``."""
    from app.services.privacy.purge_file_guard import protected_file_pred

    return exists().where(
        Speaker.profile_id == SpeakerProfile.id,
        Speaker.media_file_id.in_(select(MediaFile.id).where(protected_file_pred())),
    )


def _count_tenant_files(db: Session, scope: PurgeScope, *conditions: ColumnElement[bool]) -> int:
    """Files of the tenant scope with at least one speaker that also match ``conditions``."""
    has_speaker = exists().where(Speaker.media_file_id == MediaFile.id)
    statement = (
        select(func.count())
        .select_from(MediaFile)
        .where(*scope.tenant_filters(MediaFile), has_speaker, *conditions)
    )
    return int(db.execute(statement).scalar_one())


def count_files_held(db: Session, scope: PurgeScope) -> int:
    """Tenant-scope files with speakers that are under a legal hold."""
    return _count_tenant_files(db, scope, held_pred())


def count_files_quarantined(db: Session, scope: PurgeScope) -> int:
    """Tenant-scope files with speakers that are quarantined and not held."""
    return _count_tenant_files(db, scope, ~held_pred(), MediaFile.is_quarantined.is_(True))


def count_profiles_retained(db: Session, scope: PurgeScope) -> int:
    """Tenant-scope profiles that keep the voice of a protected file."""
    statement = (
        select(func.count())
        .select_from(SpeakerProfile)
        .where(*scope.tenant_filters(SpeakerProfile), profile_keeps_protected_voice())
    )
    return int(db.execute(statement).scalar_one())

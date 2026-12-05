"""Which voices of the run sit on a legally held file (the finish step's fail-closed check).

A held file's voiceprints are not re-computable once their legacy copy is gone: re-diarizing a
held file is refused (``hold_guard.DESTROY_DERIVED_REFUSAL``) and erasure keeps them
(``gdpr_voiceprint_erasure`` ``keep_ids``). Until the owner rules on open question O-2, the
upgrade therefore treats them as content to preserve. ``hold_guard.held_file_ids`` is the one
definition of "held" (platform flag or an unreleased hold row). Never commits.
"""

from __future__ import annotations

from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.models.voiceprint_upgrade import VoiceprintUpgradeItem
from app.services.hold_guard import held_file_ids
from app.services.voiceprint_upgrade.repository._common import page as _page


def held_items_page(
    db: Session, run_id: int, after_speaker_id: int, limit: int
) -> list[tuple[int, str]]:
    """``(speaker_id, uuid)`` of the run's items on a held file, keyset on speaker id."""
    item = VoiceprintUpgradeItem
    rows = db.execute(
        select(item.speaker_id, Speaker.uuid)
        .join(Speaker, Speaker.id == item.speaker_id)
        .where(
            item.run_id == run_id,
            item.speaker_id > after_speaker_id,
            item.media_file_id.in_(held_file_ids()),
        )
        .order_by(item.speaker_id)
        .limit(_page(limit))
    ).all()
    return [(int(s), str(u)) for s, u in rows]


def held_profiles_page(db: Session, after_profile_id: int, limit: int) -> list[tuple[int, str]]:
    """``(profile_id, uuid)`` of profiles holding a speaker of a held file, keyset on id."""
    holding = select(Speaker.profile_id).where(
        Speaker.profile_id.is_not(None), Speaker.media_file_id.in_(held_file_ids())
    )
    rows = db.execute(
        select(SpeakerProfile.id, SpeakerProfile.uuid)
        .where(SpeakerProfile.id > after_profile_id, SpeakerProfile.id.in_(holding))
        .order_by(SpeakerProfile.id)
        .limit(_page(limit))
    ).all()
    return [(int(i), str(u)) for i, u in rows]


def held_profile_ids(db: Session, profile_ids: Sequence[int]) -> set[int]:
    """Which of these profiles hold a speaker of a held file (one statement)."""
    ids = sorted({int(i) for i in profile_ids})
    if not ids:
        return set()
    rows = db.execute(
        select(Speaker.profile_id)
        .where(Speaker.profile_id.in_(ids), Speaker.media_file_id.in_(held_file_ids()))
        .distinct()
    ).all()
    return {int(r[0]) for r in rows}

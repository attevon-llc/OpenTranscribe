"""A confirmed live identity carried onto the batch speaker restarts its voiceprint's clock.

``test_profile_interaction_sites.py`` proves ``_give`` calls ``touch_profile_interaction``; this
proves the stamp lands on the carried profile and on no other.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime

from sqlalchemy import text

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.live.identity_carry import ConfirmedIdentity
from app.services.live.identity_carry import _give

_OLD = datetime(2020, 1, 1, tzinfo=UTC)


def _batch_speaker(db, user) -> Speaker:
    media = MediaFile(
        uuid=uuid_pkg.uuid4(),
        user_id=user.id,
        filename="live.wav",
        storage_path="",
        content_type="audio/wav",
        file_size=1,
        status=FileStatus.COMPLETED,
    )
    db.add(media)
    db.flush()
    speaker = Speaker(media_file_id=media.id, user_id=user.id, name="SPEAKER_00")
    db.add(speaker)
    db.flush()
    return speaker


def _old_profile(db, user) -> SpeakerProfile:
    profile = SpeakerProfile(user_id=user.id, name=f"carry-{uuid_pkg.uuid4().hex[:8]}")
    db.add(profile)
    db.flush()
    db.execute(
        text("UPDATE speaker_profile SET last_interaction_at = :t WHERE id = :i"),
        {"t": _OLD, "i": profile.id},
    )
    return profile


def _clock(db, profile) -> datetime:
    value: datetime = db.execute(
        text("SELECT last_interaction_at FROM speaker_profile WHERE id = :i"), {"i": profile.id}
    ).scalar_one()
    return value


def _identity(speaker_id: int, profile_id: int | None, user_id: int) -> ConfirmedIdentity:
    return ConfirmedIdentity(
        speaker_id=speaker_id,
        display_name="Ada Lovelace",
        profile_id=profile_id,
        user_id=user_id,
        spans=[],
    )


def test_carrying_a_linked_identity_stamps_its_profile(db_session, normal_user):
    profile = _old_profile(db_session, normal_user)
    speaker = _batch_speaker(db_session, normal_user)

    _give(db_session, int(speaker.id), _identity(0, int(profile.id), int(normal_user.id)))

    assert speaker.profile_id == profile.id
    assert _clock(db_session, profile) > _OLD


def test_carrying_a_name_without_a_profile_stamps_nothing(db_session, normal_user):
    bystander = _old_profile(db_session, normal_user)
    speaker = _batch_speaker(db_session, normal_user)

    _give(db_session, int(speaker.id), _identity(0, None, int(normal_user.id)))

    assert speaker.profile_id is None
    assert _clock(db_session, bystander) == _OLD

"""The catch-up phase's selection: untouched speakers of files uploaded during the run.

A speaker qualifies only if nobody has said anything about it: no name, no profile, no
``identity_source``, not ``verified``, no identity event in its history (an unlink or a cleared
name leaves one), no blacklist entry and no cannot-link pair. Its file must be available (not
trashed or quarantined, ``file_availability.available_pred``) and its consent not ``declined``.
Never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import exists
from sqlalchemy import or_
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCannotLink
from app.models.speaker import SpeakerProfileBlacklist
from app.models.speaker_identity_event import SpeakerIdentityEvent
from app.services.files.file_availability import available_pred
from app.services.voiceprint_upgrade.repository._common import page as _page


@dataclass(frozen=True)
class CatchupSpeaker:
    """An untouched speaker of a file uploaded during the run."""

    speaker_id: int
    speaker_uuid: str
    media_file_id: int
    user_id: int
    #: The FILE's tenant (``media_file.organization_id``): the pipeline never stamps the
    #: speaker row's own column, so a speaker's tenant is always read from its file.
    file_organization_id: int | None


def catchup_speakers(
    db: Session, since: datetime, after_speaker_id: int, limit: int
) -> list[CatchupSpeaker]:
    """The next page of untouched speakers on available, consenting files uploaded since ``since``.

    Keyset on the speaker's primary key, one statement.
    """
    untouched = (
        Speaker.profile_id.is_(None),
        Speaker.display_name.is_(None),
        Speaker.identity_source.is_(None),
        Speaker.verified.is_not(True),
        ~exists().where(SpeakerIdentityEvent.speaker_id == Speaker.id),
        ~exists().where(SpeakerProfileBlacklist.speaker_id == Speaker.id),
        ~exists().where(
            or_(
                SpeakerCannotLink.speaker_id == Speaker.id,
                SpeakerCannotLink.cannot_link_speaker_id == Speaker.id,
            )
        ),
    )
    rows = db.execute(
        select(
            Speaker.id,
            Speaker.uuid,
            Speaker.media_file_id,
            MediaFile.user_id,
            MediaFile.organization_id,
        )
        .join(MediaFile, MediaFile.id == Speaker.media_file_id)
        .where(
            Speaker.id > after_speaker_id,
            MediaFile.upload_time >= since,
            available_pred(),
            MediaFile.voiceprint_consent != "declined",
            *untouched,
        )
        .order_by(Speaker.id)
        .limit(_page(limit))
    ).all()
    return [
        CatchupSpeaker(int(s), str(u), int(f), int(o), int(g) if g is not None else None)
        for s, u, f, o, g in rows
    ]

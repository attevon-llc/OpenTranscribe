"""Rows for the audio-masking tests: a transcribed recording with one cached profanity span.

The span covers the first word of ``TEXT``; ``words`` (optional) are its timings. Shared by the
decision, render and delivery suites, which differ only in what they stub around the rows.
"""

from __future__ import annotations

import uuid

from app.models.media import MediaFile
from app.models.prompt import UserSetting
from app.models.transcript_segment import TranscriptSegment

TEXT = "Damn it, call me."
FIRST_WORD_SPAN = {
    "char_start": 0,
    "char_end": 4,
    "category": "profanity",
    "entity_type": "PROFANITY",
    "detector": "wordlist",
}


def make_masked_file(
    db_session,
    owner,
    *,
    filename: str = "amask.mp4",
    storage_path: str = "media/test/amask.mp4",
    content_type: str = "video/mp4",
    status: str = "completed",
    redaction_status: str = "done",
    audio_stream_index: int | None = None,
    words: list[dict] | None = None,
    start_time: float = 0.0,
) -> MediaFile:
    """A file owned by ``owner`` with one segment of ``TEXT`` carrying ``FIRST_WORD_SPAN``."""
    media_file = MediaFile(
        uuid=str(uuid.uuid4()),
        filename=filename,
        storage_path=storage_path,
        content_type=content_type,
        file_size=1024,
        user_id=owner.id,
        status=status,
        redaction_status=redaction_status,
        audio_stream_index=audio_stream_index,
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    db_session.add(
        TranscriptSegment(
            uuid=str(uuid.uuid4()),
            media_file_id=media_file.id,
            start_time=start_time,
            end_time=3.0,
            text=TEXT,
            words=words,
            redactions=[dict(FIRST_WORD_SPAN)],
        )
    )
    db_session.commit()
    return media_file


def opt_in_to_redaction(db_session, user, **prefs: str) -> None:
    """Redaction on for profanity, with whatever else ``prefs`` sets (audio masking stays off)."""
    stored = {
        "redaction_enabled": "true",
        "redaction_categories": '["profanity"]',
        **prefs,
    }
    for key, value in stored.items():
        db_session.add(UserSetting(user_id=user.id, setting_key=key, setting_value=value))
    db_session.commit()


def opt_in_to_audio_masking(db_session, user, **prefs: str) -> None:
    """As :func:`opt_in_to_redaction`, with the user's own audio masking switched on."""
    opt_in_to_redaction(db_session, user, redaction_mask_audio="true", **prefs)

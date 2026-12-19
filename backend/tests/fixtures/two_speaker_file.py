"""A completed file with two speakers and one segment each, for the re-diarize and reindex suites."""

from __future__ import annotations

import uuid
from typing import Any

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.transcript_segment import TranscriptSegment


def make_file_with_two_speakers(
    db, user, *, prefix: str
) -> tuple[MediaFile, Speaker, Speaker, TranscriptSegment, TranscriptSegment]:
    """Committed file, ``SPEAKER_00`` and ``SPEAKER_01``, and their two 5-second segments."""
    media_file = MediaFile(
        user_id=user.id,
        filename=f"{prefix}-{uuid.uuid4().hex[:8]}.wav",
        storage_path=f"test/{prefix}/{uuid.uuid4().hex[:8]}.wav",
        content_type="audio/wav",
        file_size=1000,
        status=FileStatus.COMPLETED,
    )
    db.add(media_file)
    db.commit()
    db.refresh(media_file)

    speaker_a = Speaker(media_file_id=media_file.id, user_id=user.id, name="SPEAKER_00")
    speaker_b = Speaker(media_file_id=media_file.id, user_id=user.id, name="SPEAKER_01")
    db.add_all([speaker_a, speaker_b])
    db.commit()
    db.refresh(speaker_a)
    db.refresh(speaker_b)

    seg1: Any = TranscriptSegment(
        media_file_id=media_file.id,
        speaker_id=speaker_a.id,
        start_time=0.0,
        end_time=5.0,
        text="the original wording nobody has corrected yet",
    )
    seg2: Any = TranscriptSegment(
        media_file_id=media_file.id,
        speaker_id=speaker_b.id,
        start_time=5.0,
        end_time=10.0,
        text="a second segment from the other speaker",
    )
    db.add_all([seg1, seg2])
    db.commit()
    db.refresh(seg1)
    db.refresh(seg2)
    return media_file, speaker_a, speaker_b, seg1, seg2

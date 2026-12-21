"""``reset_file_for_retry`` stages PENDING through the file-status state machine (D-007).

The reset used to assign ``media_file.status = PENDING`` directly, which on a quarantined file
replaced ``QUARANTINED`` with ``PENDING``: the file looked restored while the takedown was still
in force, and ``release_file`` (which restores from ``pre_quarantine_status`` only while the
status reads ``QUARANTINED``) could no longer restore it (issue #824's failure mode). Since
the owner ruling of 2026-12-21 (D-046) the reset refuses a quarantined file outright: it would
delete the transcript the takedown is about.
"""

from __future__ import annotations

import uuid

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.jobs.file_retry import reset_file_for_retry


def test_a_retry_of_a_quarantined_file_is_refused_and_leaves_it_as_it_was(db_session, normal_user):
    media_file = MediaFile(
        user_id=normal_user.id,
        filename=f"q-{uuid.uuid4().hex[:8]}.wav",
        storage_path=f"user_{normal_user.id}/{uuid.uuid4().hex[:8]}.wav",
        file_size=1024,
        content_type="audio/wav",
        status=FileStatus.QUARANTINED,
        is_quarantined=True,
        pre_quarantine_status=FileStatus.ERROR.value,
        retry_count=0,
    )
    db_session.add(media_file)
    db_session.commit()

    assert reset_file_for_retry(db_session, int(media_file.id)) is False

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.QUARANTINED
    assert media_file.pre_quarantine_status == FileStatus.ERROR.value
    assert media_file.retry_count == 0


def test_a_retry_of_a_free_file_still_resets_it_to_pending(db_session, normal_user):
    """Control: the ordinary retry is unchanged."""
    media_file = MediaFile(
        user_id=normal_user.id,
        filename=f"f-{uuid.uuid4().hex[:8]}.wav",
        storage_path=f"user_{normal_user.id}/{uuid.uuid4().hex[:8]}.wav",
        file_size=1024,
        content_type="audio/wav",
        status=FileStatus.ERROR,
        retry_count=0,
    )
    db_session.add(media_file)
    db_session.commit()

    assert reset_file_for_retry(db_session, int(media_file.id)) is True

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.PENDING
    assert media_file.pre_quarantine_status is None

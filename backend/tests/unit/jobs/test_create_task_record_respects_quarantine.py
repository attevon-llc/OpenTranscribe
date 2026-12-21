"""``create_task_record`` opens a file's PROCESSING status through the file-status machine.

It used to assign ``media_file.status = PROCESSING`` directly, skipping the quarantine rule of
issue #824: a quarantined row still reading PENDING (status drifted from the flag) was turned
into PROCESSING, so ``release_file``, which restores only while the status reads QUARANTINED,
could no longer restore it. Through ``set_media_file_status`` the row keeps its display status
and the reached one goes to ``pre_quarantine_status`` (D-007 review F-1).
"""

from __future__ import annotations

import uuid

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.services.jobs.task_status import create_task_record


def _file(db, user, **fields) -> MediaFile:
    media_file = MediaFile(
        user_id=user.id,
        filename=f"q-{uuid.uuid4().hex[:8]}.wav",
        storage_path=f"user_{user.id}/{uuid.uuid4().hex[:8]}.wav",
        file_size=1024,
        content_type="audio/wav",
        **fields,
    )
    db.add(media_file)
    db.commit()
    return media_file


def test_a_quarantined_pending_row_keeps_its_status_and_records_processing(db_session, normal_user):
    media_file = _file(db_session, normal_user, status=FileStatus.PENDING, is_quarantined=True)

    create_task_record(
        db_session, f"t-{uuid.uuid4()}", normal_user.id, int(media_file.id), "transcription"
    )

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.PENDING
    assert media_file.pre_quarantine_status == FileStatus.PROCESSING.value


def test_a_free_pending_row_still_moves_to_processing(db_session, normal_user):
    """Control: the ordinary first task of a file is unchanged."""
    media_file = _file(db_session, normal_user, status=FileStatus.PENDING)
    task_id = f"t-{uuid.uuid4()}"

    create_task_record(db_session, task_id, normal_user.id, int(media_file.id), "transcription")

    db_session.refresh(media_file)
    assert media_file.status == FileStatus.PROCESSING
    assert media_file.pre_quarantine_status is None
    assert media_file.active_task_id == task_id

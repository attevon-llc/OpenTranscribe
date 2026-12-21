"""Stuck-file recovery never heals a file into a false COMPLETED.

The scan set a file COMPLETED whenever its ``active_task_id`` read SUCCESS in Celery, without
checking that a transcript exists (``active_task_id`` names any task that made a task row, and
several return a plain dict on cancel, supersede or error), and wrote ``status`` directly past the
takedown-aware ``apply_processing_status``.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from unittest.mock import patch

import pytest

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment

pytestmark = pytest.mark.unit


class _Result:
    def __init__(self, state: str) -> None:
        self.state = state


def _processing_file(db, owner, *, segments: bool, quarantined: bool = False) -> MediaFile:
    file_uuid = uuid_pkg.uuid4()
    row = MediaFile(
        uuid=file_uuid,
        filename="stuck.wav",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=1,
        user_id=owner.id,
        status=FileStatus.PROCESSING,
        active_task_id=f"celery-{file_uuid}",
        task_last_update=datetime.now(UTC) - timedelta(hours=5),
        is_quarantined=quarantined,
    )
    db.add(row)
    db.commit()
    if segments:
        db.add(
            TranscriptSegment(
                uuid=uuid_pkg.uuid4(), media_file_id=row.id, start_time=0, end_time=1, text="hi"
            )
        )
        db.commit()
    db.refresh(row)
    return row


def _celery_says(state: str):
    return patch("app.services.jobs.stuck_file_recovery.AsyncResult", return_value=_Result(state))


def test_success_without_a_transcript_is_stuck_not_completed(db_session, normal_user):
    from app.services.jobs.stuck_file_recovery import check_for_stuck_files

    media = _processing_file(db_session, normal_user, segments=False)
    with _celery_says("SUCCESS"):
        stuck = check_for_stuck_files(db_session, stuck_threshold_hours=1)

    db_session.refresh(media)
    assert media.status == FileStatus.PROCESSING
    assert media.id in stuck


def test_success_with_a_transcript_is_completed(db_session, normal_user):
    from app.services.jobs.stuck_file_recovery import check_for_stuck_files

    media = _processing_file(db_session, normal_user, segments=True)
    with _celery_says("SUCCESS"):
        stuck = check_for_stuck_files(db_session, stuck_threshold_hours=1)

    db_session.refresh(media)
    assert media.status == FileStatus.COMPLETED
    assert media.active_task_id is None
    assert media.id not in stuck


def test_a_quarantined_file_is_left_exactly_as_the_scan_found_it(db_session, normal_user):
    """A file under takedown is not a recovery candidate at all (D-046), so the scan neither
    promotes it (not even into ``pre_quarantine_status``) nor lists it; release hands it back."""
    from app.services.jobs.stuck_file_recovery import check_for_stuck_files

    media = _processing_file(db_session, normal_user, segments=True, quarantined=True)
    with _celery_says("SUCCESS"):
        stuck = check_for_stuck_files(db_session, stuck_threshold_hours=1)

    db_session.refresh(media)
    assert media.status == FileStatus.PROCESSING
    assert media.pre_quarantine_status is None
    assert media.active_task_id == f"celery-{media.uuid}"
    assert media.id not in stuck

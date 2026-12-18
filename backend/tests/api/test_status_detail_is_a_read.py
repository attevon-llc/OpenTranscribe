"""``GET /files/{uuid}/status-detail`` is a read about one file.

It ran the deployment-wide stuck scan, which asks Celery about every candidate file of every user
and COMMITS status changes, to answer whether this one file is stuck.
"""

from __future__ import annotations

import uuid as uuid_pkg
from datetime import UTC
from datetime import datetime
from datetime import timedelta
from unittest.mock import patch

import pytest
from fastapi import status

from app.core.enums import FileStatus
from app.models.media import MediaFile
from app.models.transcript_segment import TranscriptSegment

pytestmark = pytest.mark.unit


class _Result:
    def __init__(self, state: str) -> None:
        self.state = state


def _processing_file(db, owner, *, segments: bool) -> MediaFile:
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


def test_status_detail_reads_only_the_requested_file(
    client, user_token_headers, normal_user, other_user, db_session
):
    mine = _processing_file(db_session, normal_user, segments=False)
    theirs = _processing_file(db_session, other_user, segments=True)
    mine_uuid, theirs_id = str(mine.uuid), theirs.id

    with _celery_says("SUCCESS"):
        response = client.get(f"/api/files/{mine_uuid}/status-detail", headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["is_stuck"] is True
    other = db_session.get(MediaFile, theirs_id, populate_existing=True)
    assert other is not None
    # Another user's file is neither read nor rewritten by a GET about this one.
    assert other.status == FileStatus.PROCESSING


def test_status_detail_reports_a_running_file_as_not_stuck(
    client, user_token_headers, normal_user, db_session
):
    mine = _processing_file(db_session, normal_user, segments=False)
    with _celery_says("STARTED"):
        response = client.get(f"/api/files/{mine.uuid}/status-detail", headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["is_stuck"] is False

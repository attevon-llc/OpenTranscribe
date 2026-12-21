"""``POST /api/tasks/retry/{uuid}`` fails the file's open task rows through the state machine.

The route used to assign ``task.status`` itself. It now calls ``settle_task_row`` (issue #1402,
D-007), whose logged transition is what this pins: a route that writes the row directly again
leaves no transition behind and fails here.
"""

from __future__ import annotations

import logging
import uuid as uuid_pkg

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.models.task import Task
from app.services.jobs import task_status

pytestmark = pytest.mark.usefixtures("engine_deployed")

RETRY = "/api/tasks/retry"


def test_retry_settles_each_open_row_through_the_machine(
    client, db_session, user_token_headers, normal_user, caplog
):
    file_uuid = str(uuid_pkg.uuid4())
    media_file = MediaFile(
        uuid=file_uuid,
        filename="settle_rows.wav",
        title="settle_rows",
        storage_path=f"media/test/{file_uuid}.wav",
        content_type="audio/wav",
        file_size=4096,
        status="error",
        is_public=False,
        user_id=normal_user.id,
        retry_count=0,
    )
    db_session.add(media_file)
    db_session.flush()
    task_id = f"settle-{uuid_pkg.uuid4()}"
    db_session.add(
        Task(
            id=task_id,
            user_id=normal_user.id,
            media_file_id=media_file.id,
            task_type="transcription",
            status="in_progress",
        )
    )
    db_session.commit()
    caplog.set_level(logging.DEBUG, logger=task_status.__name__)

    response = client.post(f"{RETRY}/{file_uuid}", headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK, response.text
    moves = [r.getMessage() for r in caplog.records if r.name == task_status.__name__]
    assert f"Task {task_id} state change: in_progress -> failed" in moves
    row = db_session.get(Task, task_id, populate_existing=True)
    assert row is not None
    assert (row.status, row.error_message) == ("failed", "Task marked as failed for retry")
    assert row.completed_at is not None

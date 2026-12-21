"""The engine-role re-drive leaves a waiting row of a file under takedown alone (D-046).

The re-drive re-sends a waiting row once its role reports ready. A row of a quarantined file is
not read at all: it stays waiting, takes no slot of the pass's batch, and is re-driven after
release. A row with no file (a fileless task) is still read. Real Postgres.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from sqlalchemy.orm import Session

from app.models.task import Task
from app.services.engine_roles import redrive_queries as rq
from app.services.engine_roles.roles import EngineRole
from app.services.engine_roles.unavailable import UnavailableReason
from app.services.engine_roles.waiting import WaitingState
from app.services.engine_roles.waiting import waiting_message
from app.utils.task_utils import TASK_STATUS_WAITING
from tests.fixtures.media_rows import add_media_file

pytestmark = pytest.mark.unit

TASK_TYPE = "search_indexing"
ROLE = EngineRole.TEXT_EMBED


def _waiting_row(db: Session, user_id: int, media_file_id: int | None) -> Task:
    row = Task(
        id=f"d046-{uuid.uuid4()}",
        user_id=user_id,
        media_file_id=media_file_id,
        task_type=TASK_TYPE,
        status=TASK_STATUS_WAITING,
        error_message=waiting_message(WaitingState(ROLE, UnavailableReason.NOT_READY)),
        created_at=datetime.now(UTC) - timedelta(hours=1),
        updated_at=datetime.now(UTC) - timedelta(minutes=30),
    )
    db.add(row)
    db.flush()
    return row


def _read(db: Session) -> set[str]:
    rows = rq.waiting_rows_by_role(db, [TASK_TYPE], [r.value for r in EngineRole], 50)
    return {str(t.id) for t in rows.get((TASK_TYPE, ROLE.value), [])}


def test_a_waiting_row_of_a_quarantined_file_is_not_read_for_redrive(db_session, normal_user):
    held = add_media_file(db_session, normal_user.id, commit=False, is_quarantined=True)
    free = add_media_file(db_session, normal_user.id, commit=False)
    held_row = _waiting_row(db_session, normal_user.id, held.id)
    free_row = _waiting_row(db_session, normal_user.id, free.id)
    fileless_row = _waiting_row(db_session, normal_user.id, None)

    read = _read(db_session)

    assert held_row.id not in read
    assert {free_row.id, fileless_row.id} <= read


def test_the_same_row_is_read_once_its_file_is_released(db_session, normal_user):
    """Control: only the takedown flag kept the row out."""
    media = add_media_file(db_session, normal_user.id, commit=False, is_quarantined=True)
    row = _waiting_row(db_session, normal_user.id, media.id)
    media.is_quarantined = False
    db_session.flush()

    assert row.id in _read(db_session)

"""A scan's tracking writes look the files up in ONE statement, however many files it lists.

``_record_age_skips`` used to read one ``watch_source_file`` row per file in a loop. The test
counts the SELECTs the task function runs for 2 and for 12 files (``tests/app_plan.py``
``capture``). Needs Postgres; the session is rolled back.
"""

from __future__ import annotations

import uuid as uuid_pkg
from contextlib import contextmanager

import pytest
from app_plan import capture

from app.models.watch_source import WatchSource
from app.models.watch_source import WatchSourceFile
from app.services.watch_sources.base import RemoteFileInfo
from app.tasks.watch_sources import watch_source_tasks as tasks

pytestmark = pytest.mark.unit


@pytest.fixture
def source(db_session, normal_user):
    row = WatchSource(
        uuid=uuid_pkg.uuid4(),
        user_id=normal_user.id,
        created_by=normal_user.id,
        name=f"watch-{uuid_pkg.uuid4().hex[:8]}",
        source_type="local",
        is_enabled=True,
        local_path=f"pytest/{uuid_pkg.uuid4().hex[:8]}",
    )
    db_session.add(row)
    db_session.flush()
    return row


@pytest.fixture
def scope(db_session, monkeypatch):
    @contextmanager
    def _scope():
        yield db_session

    monkeypatch.setattr(tasks, "session_scope", _scope)


def _files(count: int) -> list[RemoteFileInfo]:
    return [RemoteFileInfo(path=f"/in/{n}.mp4", name=f"{n}.mp4", size=10) for n in range(count)]


@pytest.mark.parametrize("count", [2, 12])
def test_age_skips_read_the_tracking_rows_in_one_select(db_session, source, scope, count):
    captured = capture(db_session, lambda: tasks._record_age_skips(source.id, _files(count)))

    selects = [c for c in captured if c.statement.lstrip().upper().startswith("SELECT")]
    assert len(selects) == 1
    assert db_session.query(WatchSourceFile).filter_by(watch_source_id=source.id).count() == count

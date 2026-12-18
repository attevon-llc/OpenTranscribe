"""A sweep or route that holds an open session lets go of its connection before a retry dispatch.

``schedule_file_retry`` opens sessions of its own, and an engine worker's pool is two
connections with no overflow. The recovery sweeps and the user retry route all hold a
``db`` whose last statement (``db.refresh`` inside ``update_media_file_status``) started a new
transaction, so they dispatched with a connection still out. ``schedule_file_retry_after_release``
ends that transaction first. The measure is the pool's ``checkedout()`` when the dispatch starts.
No application database is needed: a throwaway SQLite file with the worker's pool shape.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy import text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from app.services.jobs.task_recovery_service import TaskRecoveryService

pytestmark = pytest.mark.unit


@pytest.fixture
def worker_engine(tmp_path: Path) -> Iterator[Engine]:
    eng = create_engine(f"sqlite:///{tmp_path / 'pool.db'}", pool_size=2, max_overflow=0)
    try:
        yield eng
    finally:
        eng.dispose()


def test_the_callers_connection_is_returned_before_the_dispatch(worker_engine, monkeypatch):
    service = TaskRecoveryService()
    held_at_dispatch: list[int] = []

    def dispatch(file_id: int) -> bool:
        held_at_dispatch.append(worker_engine.pool.checkedout())
        return True

    monkeypatch.setattr(service, "schedule_file_retry", dispatch)

    with Session(worker_engine) as db:
        db.execute(text("SELECT 1"))
        assert worker_engine.pool.checkedout() == 1, "the sweep's own read holds a connection"

        assert service.schedule_file_retry_after_release(db, 7) is True

    assert held_at_dispatch == [0]


def test_the_dispatch_result_is_passed_back(worker_engine, monkeypatch):
    service = TaskRecoveryService()
    monkeypatch.setattr(service, "schedule_file_retry", lambda file_id: False)

    with Session(worker_engine) as db:
        assert service.schedule_file_retry_after_release(db, 7) is False

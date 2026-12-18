"""The cleanup cycle's destroy neither strands engine work nor retries without bound.

Before: a failed cancel was swallowed (``contextlib.suppress(Exception)``) and the purge ran
anyway, so the engine job kept running past the file; and an engine ``Forget`` that failed once
was left as a residual error on a row that no longer existed, so its scratch stayed forever.
"""

from __future__ import annotations

from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.engine_client.errors import EngineError
from app.services.files import file_cleanup_cycle as cycle

pytestmark = pytest.mark.unit

ENGINE_RESIDUAL = {"stage": "engine_job_cache", "file_uuid": "u", "error": "could not erase"}


def _db_with(file: MagicMock) -> MagicMock:
    db = MagicMock()
    db.query.return_value.filter.return_value.all.return_value = [file]
    return db


def _file(active_task_id: str | None = "task-1") -> MagicMock:
    file = MagicMock()
    file.id = 7
    file.uuid = "u"
    file.filename = "f.mp4"
    file.active_task_id = active_task_id
    return file


def _purged(residual: list[dict] | None = None) -> dict:
    return {"deleted": True, "file_uuid": "u", "error": None, "residual_errors": residual or []}


@pytest.fixture(autouse=True)
def no_sleep():
    with patch("time.sleep") as sleep:
        yield sleep


def _run(file: MagicMock, *, cancel, purge):
    with (
        patch("app.services.jobs.task_cancel.cancel_active_task", cancel),
        patch.object(cycle, "purge_media_file", purge),
        patch.object(cycle, "scrub_chat_citations"),
    ):
        return cycle.cleanup_service.force_cleanup_orphaned_files(_db_with(file))


def test_a_cancel_that_fails_once_is_retried_then_the_file_is_purged():
    cancel = MagicMock(side_effect=[OSError("redis down"), True])
    purge = MagicMock(return_value=_purged())

    results = _run(_file(), cancel=cancel, purge=purge)

    assert cancel.call_count == 2
    assert purge.call_count == 1
    assert results["successfully_deleted"] == 1


def test_a_cancel_that_never_succeeds_stops_the_purge_after_a_bounded_number_of_tries():
    cancel = MagicMock(side_effect=OSError("redis down"))
    purge = MagicMock(return_value=_purged())

    results = _run(_file(), cancel=cancel, purge=purge)

    assert cancel.call_count == cycle.ENGINE_STEP_ATTEMPTS
    purge.assert_not_called()
    assert results["successfully_deleted"] == 0
    assert len(results["deletion_errors"]) == 1


def test_an_engine_forget_that_fails_in_the_purge_is_retried_after_it():
    purge = MagicMock(return_value=_purged([ENGINE_RESIDUAL]))
    forget = MagicMock(side_effect=[[ENGINE_RESIDUAL], []])

    with patch.object(cycle, "forget_engine_state", forget):
        results = _run(_file(None), cancel=MagicMock(), purge=purge)

    assert forget.call_count == 2
    assert results["residual_errors"] == []


def test_an_engine_forget_that_never_succeeds_is_bounded_and_reported():
    purge = MagicMock(return_value=_purged([ENGINE_RESIDUAL]))
    forget = MagicMock(return_value=[ENGINE_RESIDUAL])

    with patch.object(cycle, "forget_engine_state", forget):
        results = _run(_file(None), cancel=MagicMock(), purge=purge)

    assert forget.call_count == cycle.ENGINE_STEP_ATTEMPTS - 1
    assert results["residual_errors"] == [ENGINE_RESIDUAL]
    assert results["successfully_deleted"] == 1


def test_forget_engine_state_reports_a_failed_erase_without_the_engines_text():
    from app.services.files import file_cleanup_service as svc

    client = MagicMock()
    client.erase_file_state.side_effect = EngineError("/secret/path", status="UNAVAILABLE")
    with (
        patch("app.engine_client.client.engine_registered", return_value=True),
        patch("app.engine_client.client.get_client", return_value=client),
    ):
        residual = svc.forget_engine_state("u")

    assert [r["stage"] for r in residual] == ["engine_job_cache"]
    assert "secret" not in residual[0]["error"]

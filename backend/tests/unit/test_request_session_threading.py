"""Service helpers an endpoint calls use the session the endpoint hands them.

Each helper below used to open a ``session_scope()`` of its own inside the request: a second
connection, blind to the request's uncommitted rows. The tests make any private session an
error and assert the helper read through the one it was given.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest
from sqlalchemy.orm import Session

from app.core.embedding_models import OPENSEARCH_DEFAULT_MODEL
from app.db import session_utils


@pytest.fixture(autouse=True)
def no_private_session(monkeypatch) -> None:
    def refuse(*_a: Any, **_k: Any) -> None:
        raise AssertionError("a helper opened a session of its own inside the request")

    monkeypatch.setattr(session_utils, "SessionLocal", refuse)
    monkeypatch.setattr(session_utils, "session_scope", refuse)


def _db_returning(rows: list[Any]) -> MagicMock:
    db = MagicMock(spec=Session)
    query = db.query.return_value
    query.filter.return_value = query
    query.distinct.return_value = query
    query.all.return_value = rows
    query.first.return_value = rows[0] if rows else None
    return db


def test_owners_of_files_reads_through_the_given_session():
    from app.services.search.reindex_scope import owners_of_files

    db = _db_returning([(3, "u-1"), (3, "u-2"), (5, "u-3")])

    assert owners_of_files(db, ["u-1", "u-2", "u-3"]) == {3: ["u-1", "u-2"], 5: ["u-3"]}
    db.commit.assert_called_once_with()  # the read transaction ends before any slow work


def test_dispatch_reindex_reads_the_owner_list_through_the_given_session():
    from app.services.search.model_switch import dispatch_reindex_for_every_owner

    db = _db_returning([(3,), (5,)])
    task = MagicMock()
    task.delay.return_value.id = "t"

    with (
        patch("app.tasks.reindex_task.reindex_transcripts_task", task),
        patch("app.services.search.model_switch.record_fanout"),
    ):
        result = dispatch_reindex_for_every_owner(3, db=db)

    assert result["reindex_users"] == 2
    db.query.assert_called_once()


def test_embedding_settings_read_through_the_given_session():
    from app.services.search.settings_service import get_search_embedding_settings

    db = _db_returning([])

    model, dimension = get_search_embedding_settings(db)

    assert model == OPENSEARCH_DEFAULT_MODEL  # the coded default: no row was stored
    assert dimension > 0
    db.query.assert_called_once()


def test_chunk_params_read_through_the_given_session():
    from app.services.search import chunking_settings

    seen: list[object] = []

    def fake_get_setting_int(db: object, key: str, default: int) -> int:
        seen.append(db)
        return default

    db = MagicMock()
    with patch("app.services.system_settings_service.get_setting_int", fake_get_setting_int):
        chunking_settings.resolve_chunk_params(db)

    assert seen == [db, db]


def test_the_run_store_reads_recent_runs_through_the_given_session():
    from app.services.search import chunk_rebuild_run as runs

    db = MagicMock()
    with patch.object(runs.queries, "list_runs", return_value=[]) as listed:
        assert runs.recent_runs(5, db) == []

    assert listed.call_args.args[0] is db


def test_owner_ids_resolve_through_the_given_session():
    from app.api.endpoints.files import reprocess_dispatch

    db = MagicMock()
    media_file = MagicMock(id=11, user_id=4)
    with patch("app.services.uuid_helpers.get_file_by_uuid", return_value=media_file) as lookup:
        assert reprocess_dispatch._owner_ids("f-uuid", None, None, db) == (11, 4)

    assert lookup.call_args.args[0] is db


def test_the_named_stage_dispatch_hands_its_session_to_the_stage(monkeypatch):
    from app.api.endpoints.files import reprocess_dispatch
    from app.core.pipeline_stages import ReprocessStage

    seen: list[object] = []
    monkeypatch.setitem(
        reprocess_dispatch.STAGE_DISPATCHERS,
        ReprocessStage.SEARCH_INDEXING,
        lambda file_uuid, file_id, user_id, db: seen.append(db),
    )
    monkeypatch.delenv("SKIP_CELERY", raising=False)
    db = MagicMock()

    reprocess_dispatch.dispatch_task_by_name("search_indexing", "f", db=db)

    assert seen == [db]


def test_a_manual_rediarize_checks_the_gate_and_plan_on_the_given_session(monkeypatch):
    from app.api.endpoints.files import reprocess_dispatch

    db = MagicMock()
    seen: dict[str, object] = {}

    def gate(session: object, _file: object) -> None:
        seen["gate"] = session

    def plan_for_user(session: object, _owner: int) -> Any:
        seen["plan"] = session
        raise RuntimeError("stop after the reads")

    monkeypatch.setattr(reprocess_dispatch, "get_file_by_public_uuid", lambda s, _u: MagicMock())
    monkeypatch.setattr("app.legal.processing_gate.require_processing_allowed_for_file", gate)
    monkeypatch.setattr("app.services.pipeline_plan_inputs.plan_for_user", plan_for_user)

    with pytest.raises(RuntimeError, match="stop after the reads"):
        reprocess_dispatch._dispatch_manual_rediarize("f", 4, downstream_tasks=None, db=db)

    assert seen == {"gate": db, "plan": db}

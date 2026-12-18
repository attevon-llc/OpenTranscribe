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

from app.core.embedding_models import OPENSEARCH_DEFAULT_MODEL
from tests.unit._request_session import db_returning
from tests.unit._request_session import forbid_private_sessions


@pytest.fixture(autouse=True)
def no_private_session(monkeypatch) -> None:
    forbid_private_sessions(monkeypatch)


def test_owners_of_files_reads_through_the_given_session():
    from app.services.search.reindex_scope import owners_of_files

    db = db_returning([(3, "u-1"), (3, "u-2"), (5, "u-3")])

    assert owners_of_files(db, ["u-1", "u-2", "u-3"]) == {3: ["u-1", "u-2"], 5: ["u-3"]}
    db.commit.assert_called_once_with()  # the read transaction ends before any slow work


def test_dispatch_reindex_reads_the_owner_list_through_the_given_session():
    from app.services.search.model_switch import dispatch_reindex_for_every_owner

    db = db_returning([(3,), (5,)])
    task = MagicMock()
    task.delay.return_value.id = "t"

    with (
        patch("app.tasks.search.reindex_task.reindex_transcripts_task", task),
        patch("app.services.search.model_switch.record_fanout"),
    ):
        result = dispatch_reindex_for_every_owner(3, db=db)

    assert result["reindex_users"] == 2
    db.query.assert_called_once()


def test_embedding_settings_read_through_the_given_session():
    from app.services.search.settings_service import get_search_embedding_settings

    db = db_returning([])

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
    with patch("app.services.system.system_settings_service.get_setting_int", fake_get_setting_int):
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
    with patch(
        "app.services.access.uuid_helpers.get_file_by_uuid", return_value=media_file
    ) as lookup:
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
    monkeypatch.setattr(
        "app.services.transcription.pipeline_plan_inputs.plan_for_user", plan_for_user
    )

    with pytest.raises(RuntimeError, match="stop after the reads"):
        reprocess_dispatch._dispatch_manual_rediarize("f", 4, downstream_tasks=None, db=db)

    assert seen == {"gate": db, "plan": db}


def test_the_acl_clause_reads_the_readable_collections_through_the_given_session():
    from app.services.search.access_filter import access_filter_clause

    db = db_returning([])
    with patch(
        "app.services.media_collections.collection_visibility.org_readable_collection_ids",
        return_value=[4, 9],
    ) as readable:
        clause = access_filter_clause(3, 11, db=db)

    assert readable.call_args.args[0] is db
    should = clause["bool"]["filter"][0]["bool"]["should"]
    assert {"terms": {"collection_ids": [4, 9]}} in should
    db.commit.assert_called_once_with()  # the read ends before the OpenSearch call


def test_a_personal_acl_clause_reads_nothing():
    from app.services.search.access_filter import access_filter_clause

    db = db_returning([])

    access_filter_clause(3, None, db=db)

    assert db.method_calls == []


def test_the_collection_filter_reads_its_members_through_the_given_session():
    from app.services.search.filters import _collection_filter_clause

    db = db_returning([])
    with patch(
        "app.services.media_collections.collection_visibility.collection_member_file_uuids",
        return_value=["f-1"],
    ) as members:
        clause = _collection_filter_clause(8, db)

    assert members.call_args.args[0] is db
    assert clause == {"terms": {"file_uuid": ["f-1"]}}


def test_build_filters_hands_its_session_to_both_clause_readers():
    from app.services.search import filters

    db = db_returning([])
    seen: list[object] = []

    def members(session: object, _collection_id: int, _cap: int) -> list[str]:
        seen.append(session)
        return ["f-1"]

    def readable(session: object, _user: int, _org: int) -> list[int]:
        seen.append(session)
        return [4]

    with (
        patch(
            "app.services.media_collections.collection_visibility.org_readable_collection_ids",
            readable,
        ),
        patch(
            "app.services.media_collections.collection_visibility.collection_member_file_uuids",
            members,
        ),
    ):
        clauses = filters._build_filters(
            3, None, None, None, None, collection_id=8, organization_id=11, db=db
        )

    assert seen == [db, db]
    assert {"terms": {"file_uuid": ["f-1"]}} in clauses


def test_the_snippet_redaction_policy_is_read_through_the_given_session():
    from app.services.search.snippet_redaction import _resolve_redaction_config

    db = db_returning([])
    sentinel = object()
    with patch(
        "app.services.redaction.config.resolve_effective_config", return_value=sentinel
    ) as resolve:
        assert _resolve_redaction_config(3, 11, db) is sentinel

    assert resolve.call_args.args[0] is db


def test_an_unreadable_redaction_policy_rolls_the_borrowed_session_back():
    from app.services.search.snippet_redaction import _resolve_redaction_config

    db = db_returning([])
    with patch(
        "app.services.redaction.config.resolve_effective_config", side_effect=RuntimeError("down")
    ):
        assert _resolve_redaction_config(3, 11, db) is None

    db.rollback.assert_called_once_with()


def test_the_synonym_save_goes_through_the_request_session(tmp_path, monkeypatch):
    from app.services.search import synonyms

    saved: list[object] = []
    monkeypatch.setattr(synonyms, "synonyms_supported", lambda: True)
    monkeypatch.setattr(synonyms, "refresh_search_analyzers", lambda _client: None)
    monkeypatch.setattr(
        synonyms, "set_setting", lambda db, _key, _value, _description=None: saved.append(db)
    )
    db = db_returning([])

    synonyms.apply_state(MagicMock(), enabled=True, rules=["a, b"], db=db, directory=tmp_path)

    assert saved == [db]


def test_the_embeddable_speaker_count_reads_through_the_given_session():
    from app.tasks.embedding_migration_v4_scope import _count_embeddable_speakers_per_file

    db = MagicMock()
    db.query.return_value.join.return_value.filter.return_value.group_by.return_value.all.return_value = [
        (5, 2)
    ]

    assert _count_embeddable_speakers_per_file([5], db) == {5: 2}

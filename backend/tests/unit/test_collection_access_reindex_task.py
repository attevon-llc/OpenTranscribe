"""``update_file_access_index_for_collection`` walks a collection a page at a time.

The share and delete routes used to load every member id and ship the whole list through the
broker. They now send the collection id; the worker pages the members (or, for a deleted
collection whose member rows the cascade removed, the files the search index still files under
that id) and rewrites each page with the pass ``update_file_access_index`` runs. No database and
no OpenSearch: both are recording fakes.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.core import task_replay as tr
from app.services.holds import content_hold_queries as chq
from app.services.holds.hold_guard import held_file_ids
from app.services.media_collections import collection_queries as cq
from app.services.search import collection_file_index
from app.tasks.search import search_file_field_tasks as tasks

pytestmark = pytest.mark.unit

MEMBERS = [11, 12, 13, 14, 15]


class FakeClient:
    """Records the ACL writes and the composite-aggregation pages the task asks for."""

    def __init__(self, indexed: list[int] | None = None) -> None:
        self.written: list[int] = []
        self.searches: list[dict[str, Any]] = []
        self._indexed = indexed or []
        self.indices = SimpleNamespace(refresh=lambda **_kw: None)

    def update_by_query(self, *, body: dict[str, Any], **_kw: Any) -> dict:
        self.written.append(body["query"]["term"]["file_id"])
        return {"updated": 1, "version_conflicts": 0}

    def search(self, *, body: dict[str, Any], **_kw: Any) -> dict:
        self.searches.append(body)
        composite = body["aggs"]["files"]["composite"]
        after = (composite.get("after") or {}).get("file_id", -1)
        page = [f for f in self._indexed if f > after][: composite["size"]]
        return {"aggregations": {"files": {"buckets": [{"key": {"file_id": f}} for f in page]}}}


@pytest.fixture
def world(monkeypatch):
    client = FakeClient(indexed=[21, 22, 23])
    bumps: list[int] = []
    member_calls: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def session_scope():
        yield SimpleNamespace(query=lambda *_a: SimpleNamespace(filter=lambda *_a, **_k: []))

    def member_page(_db, collection_id, *, after_file_id, limit):
        member_calls.append({"collection": collection_id, "after": after_file_id, "limit": limit})
        return [m for m in MEMBERS if m > (after_file_id or 0)][:limit]

    monkeypatch.setattr("app.db.session_utils.session_scope", session_scope)
    monkeypatch.setattr("app.services.opensearch_service.get_opensearch_client", lambda: client)
    monkeypatch.setattr(
        "app.services.access.permission_service.PermissionService.get_users_with_file_access",
        staticmethod(lambda _db, _fid: [1]),
    )
    monkeypatch.setattr(cq, "collection_member_file_id_page", member_page)
    monkeypatch.setattr(
        "app.services.chat.retrieval_cache.bump_corpus_version", lambda: bumps.append(1)
    )
    monkeypatch.setattr(tasks, "ACCESS_REINDEX_PAGE", 2)
    return SimpleNamespace(client=client, bumps=bumps, member_calls=member_calls)


def test_a_live_collection_is_walked_by_keyset_pages_and_every_member_is_rewritten(world):
    result = tasks.update_file_access_index_for_collection.run(7)

    assert world.client.written == MEMBERS
    assert [c["after"] for c in world.member_calls] == [None, 12, 14]
    assert {c["limit"] for c in world.member_calls} == {2}
    assert {c["collection"] for c in world.member_calls} == {7}
    assert (result["status"], result["files"], result["errors"]) == ("success", 5, 0)
    assert world.client.searches == []


def test_a_deleted_collection_is_walked_from_the_index_not_from_member_rows(world):
    result = tasks.update_file_access_index_for_collection.run(7, collection_deleted=True)

    assert world.client.written == [21, 22, 23]
    assert world.member_calls == []
    first = world.client.searches[0]
    assert first["query"] == {"term": {"collection_ids": 7}}
    assert "after" not in first["aggs"]["files"]["composite"]
    assert world.client.searches[1]["aggs"]["files"]["composite"]["after"] == {"file_id": 22}
    assert result["files"] == 3


def test_the_corpus_version_bumps_once_for_the_whole_walk(world):
    tasks.update_file_access_index_for_collection.run(7)
    assert world.bumps == [1]


def test_an_empty_collection_writes_nothing(world, monkeypatch):
    monkeypatch.setattr(tasks, "ACCESS_REINDEX_PAGE", 2)
    world.client._indexed = []
    result = tasks.update_file_access_index_for_collection.run(8, collection_deleted=True)
    assert world.client.written == []
    assert result["files"] == 0


def test_without_an_opensearch_client_the_task_skips_and_does_not_bump(world, monkeypatch):
    monkeypatch.setattr("app.services.opensearch_service.get_opensearch_client", lambda: None)
    assert tasks.update_file_access_index_for_collection.run(7) == {
        "status": "skipped",
        "reason": "no_opensearch",
    }
    assert world.bumps == []


def test_a_replay_sends_the_same_writes(world):
    tasks.update_file_access_index_for_collection.run(7)
    first = list(world.client.written)
    tasks.update_file_access_index_for_collection.run(7)
    assert world.client.written == first + first


def test_the_task_is_routed_to_the_utility_queue_and_is_replayable():
    from app.core.celery import celery_app

    name = tasks.update_file_access_index_for_collection.name
    assert celery_app.conf.task_routes[name] == {"queue": "utility"}
    assert tr.is_replayable(name)


def test_the_index_page_asks_for_file_ids_after_the_last_one_seen():
    client = FakeClient(indexed=[1, 2, 3, 4])
    assert collection_file_index.indexed_file_ids_page(client, 9, after_file_id=None, size=3) == [
        1,
        2,
        3,
    ]
    assert collection_file_index.indexed_file_ids_page(client, 9, after_file_id=3, size=3) == [4]


def _sql(stmt: Any) -> str:
    compiled = stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    return " ".join(str(compiled).split()).upper()


def test_the_held_member_probe_is_one_bounded_statement_over_the_hold_guard():
    db = MagicMock(spec=Session)
    db.scalars.return_value = iter([5, 6])

    assert chq.held_member_file_ids(db, 3, limit=2) == [5, 6]
    seen = [call.args[0] for call in db.scalars.call_args_list]
    assert len(seen) == 1
    sql = _sql(seen[0])
    # "Held" is the guard's own set, word for word: a hand-written copy of the predicate missed
    # every new hold source until someone found this site.
    assert f"COLLECTION_MEMBER.MEDIA_FILE_ID IN ({_sql(held_file_ids())})" in sql
    assert "COLLECTION_MEMBER.COLLECTION_ID = 3" in sql
    assert "ORDER BY COLLECTION_MEMBER.MEDIA_FILE_ID, COLLECTION_MEMBER.ID" in sql
    assert sql.rstrip().endswith("LIMIT 2")


def test_deleting_a_collection_leaves_its_members_to_the_database():
    from app.models.collection import Collection

    for name in ("collection_members", "shares"):
        assert getattr(Collection, name).property.passive_deletes is True

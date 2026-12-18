"""``group_file_index_service`` — the shared file-set derivation + dispatch helper.

Extracted from ``api/endpoints/access/groups.py``'s ``_reindex_group_shared_files`` so a
SCIM- or directory-driven membership change can dispatch the same
``update_file_access_index`` reindex the admin-UI membership endpoints already
trigger, instead of a stale ``accessible_user_ids`` surviving indefinitely on every
file shared with a group whose membership changed outside the groups UI.

No real database: the file-set query is a repository function
(``group_queries.shared_file_ids``, tested against Postgres in
``tests/unit/access/test_access_query_plans.py``); here it is replaced to test the dispatch.
"""

# mypy: disable-error-code="arg-type"
from __future__ import annotations

import uuid

import pytest

from app.models.group import UserGroup
from app.models.sharing import CollectionShare
from app.services.access import group_file_index_service as svc


def _group(gov) -> UserGroup:
    group = UserGroup(name=f"g-{uuid.uuid4().hex}", owner_id=gov.admin.id)
    gov.db.add(group)
    gov.db.flush()
    return group


def _share(gov, collection, group) -> None:
    gov.db.add(
        CollectionShare(
            collection_id=collection.id,
            shared_by_id=gov.alice.id,
            target_type="group",
            target_group_id=group.id,
            permission="viewer",
        )
    )
    gov.db.flush()


@pytest.mark.unit
class TestGetGroupSharedFileIds:
    """Against Postgres: the file set is one joined statement (``group_queries``)."""

    def test_no_shared_collections_yields_no_files(self, gov):
        assert svc.get_group_shared_file_ids(gov.db, _group(gov).id) == []

    def test_files_in_a_shared_collection_are_returned(self, gov):
        group, file = _group(gov), gov.file(gov.alice)
        collection = gov.collection(gov.alice)
        gov.put(collection, file)
        _share(gov, collection, group)
        assert svc.get_group_shared_file_ids(gov.db, group.id) == [file.id]

    def test_a_collection_shared_with_a_different_group_is_excluded(self, gov):
        group, other, file = _group(gov), _group(gov), gov.file(gov.alice)
        collection = gov.collection(gov.alice)
        gov.put(collection, file)
        _share(gov, collection, other)
        assert svc.get_group_shared_file_ids(gov.db, group.id) == []

    def test_files_are_deduplicated_across_several_shared_collections(self, gov):
        group = _group(gov)
        first, second = gov.file(gov.alice), gov.file(gov.alice)
        one, two = gov.collection(gov.alice), gov.collection(gov.alice)
        gov.put(one, first)
        gov.put(two, first, second)
        _share(gov, one, group)
        _share(gov, two, group)
        assert sorted(svc.get_group_shared_file_ids(gov.db, group.id)) == sorted(
            [first.id, second.id]
        )


class TestReindexGroupSharedFiles:
    def test_dispatches_the_reindex_task_with_the_derived_file_ids(self, monkeypatch):
        dispatched: list[list[int]] = []
        monkeypatch.setattr(
            svc.celery_app,
            "send_task",
            lambda name, args, **_kw: (
                dispatched.append(args[0]) if name == svc.UPDATE_FILE_ACCESS_INDEX_TASK else None
            ),
        )
        monkeypatch.setattr(svc.queries, "shared_file_ids", lambda _db, _group_id: [101])

        svc.reindex_group_shared_files(object(), group_id=7)

        assert dispatched == [[101]]

    def test_a_group_sharing_nothing_dispatches_no_task(self, monkeypatch):
        """Must-fire control: a group with no shared collection is a real no-dispatch
        case, so this test cannot pass by dispatching unconditionally."""
        dispatched: list[list[int]] = []
        monkeypatch.setattr(
            svc.celery_app,
            "send_task",
            lambda name, args, **_kw: (
                dispatched.append(args[0]) if name == svc.UPDATE_FILE_ACCESS_INDEX_TASK else None
            ),
        )

        monkeypatch.setattr(svc.queries, "shared_file_ids", lambda _db, _group_id: [])
        svc.reindex_group_shared_files(object(), group_id=7)

        assert dispatched == []

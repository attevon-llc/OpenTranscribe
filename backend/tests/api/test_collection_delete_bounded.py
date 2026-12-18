"""``DELETE /collections/{uuid}`` is bounded and refuses a held member without loading the list.

The delete used to load every member id (to freeze-check and to reindex) and the ORM then loaded
and deleted every member row one at a time, so statements and memory grew with the collection.
Now one ``EXISTS`` statement names the held members, the database cascades the rest, and the
reindex is a task keyed on the collection id.

Needs Postgres (``db_session`` through the ``client`` fixture).
"""

from __future__ import annotations

import pytest
from fastapi import status

from app.models.collection import Collection
from app.models.collection import CollectionMember
from tests.fixtures.query_budget import count_at_two_sizes

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def no_broker(monkeypatch):
    from app.api.endpoints.media_collections import media_collections

    sent: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(
        media_collections.update_file_access_index_for_collection,
        "delay",
        lambda *a, **k: sent.append((a, k)),
    )
    return sent


def _members(gov, collection_id: int) -> int:
    return int(
        gov.db.query(CollectionMember)
        .filter(CollectionMember.collection_id == collection_id)
        .count()
    )


def test_a_held_member_refuses_the_delete_and_nothing_is_removed_or_reindexed(
    client, gov, no_broker
):
    collection = gov.collection(gov.alice)
    held = gov.file(gov.alice, legal_hold=True)
    gov.put(collection, gov.file(gov.alice), held)
    with gov.acting_as(gov.alice):
        refused = client.delete(f"/api/collections/{collection.uuid}")
    assert refused.status_code == status.HTTP_409_CONFLICT, refused.text
    assert gov.db.get(Collection, collection.id) is not None
    assert _members(gov, collection.id) == 2
    assert no_broker == []


def test_every_member_is_cascaded_and_the_reindex_names_only_the_collection(client, gov, no_broker):
    collection = gov.collection(gov.alice)
    gov.put(collection, *[gov.file(gov.alice) for _ in range(3)])
    cid = collection.id
    with gov.acting_as(gov.alice):
        assert client.delete(f"/api/collections/{collection.uuid}").status_code == 200
    assert _members(gov, cid) == 0
    assert no_broker == [((cid,), {"collection_deleted": True})]


def test_deleting_costs_the_same_statements_for_a_small_and_a_large_collection(
    client, gov, no_broker
):
    by_size: dict[int, Collection] = {}
    for size in (2, 12):
        collection = gov.collection(gov.alice)
        gov.put(collection, *[gov.file(gov.alice) for _ in range(size)])
        by_size[size] = collection
    uuids = {size: str(c.uuid) for size, c in by_size.items()}
    ids = {size: c.id for size, c in by_size.items()}
    # The members are in the session's identity map from the setup above; the ORM must not
    # need them to delete the collection.
    gov.db.expire_all()

    def call(size: int) -> None:
        with gov.acting_as(gov.alice):
            assert client.delete(f"/api/collections/{uuids[size]}").status_code == 200

    def control(size: int) -> None:
        assert gov.db.get(Collection, ids[size]) is None
        assert _members(gov, ids[size]) == 0

    count_at_two_sizes(call, gov.db.connection(), budget=40, control=control)

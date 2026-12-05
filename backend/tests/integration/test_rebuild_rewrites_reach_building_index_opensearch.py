"""Rewrites reach the building index; reads see one copy; the swap moves reads atomically.

#1232 Lane A against a REAL OpenSearch. Pending wave run. A versioned live index and a
building index are set up behind a throwaway write alias with the real action lists
(``chunk_index_topology``) and the real ``alias_swap``:

- an ACL rewrite (``update_by_query``) and an erasure (``delete_by_query``) issued through the
  write alias mid-build are present in the building index;
- a search through the read alias returns each document once during the build;
- a bulk write through the write alias lands only in the live (write) index;
- after ``swap_actions`` the read alias names only the new index and the old one still takes
  rewrites (the rollback window).
"""

from __future__ import annotations

import os
import uuid

import pytest

from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): alias semantics need a real cluster.",
    ),
]


@pytest.fixture
def building_plane(monkeypatch: pytest.MonkeyPatch):
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.alias_swap import apply_alias_actions
    from app.services.search import chunk_index_topology as topology
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "the integration marker promised a reachable cluster"
    prefix = f"e2e-chunks-rw-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", prefix)
    monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", f"{prefix}-read")
    live, building = topology.versioned_index_name(1), topology.versioned_index_name(2)
    try:
        for name in (live, building):
            create_test_index(client, name, index_admin._get_index_body_with_dimension(384))
        apply_alias_actions(client, topology.create_actions(live))
        for target in (live, building):
            client.index(
                index=target,
                id="f1_0",
                body={"file_uuid": "f1", "chunk_index": 0, "accessible_user_ids": [1, 2]},
            )
            client.index(index=target, id="f2_0", body={"file_uuid": "f2", "chunk_index": 0})
        apply_alias_actions(client, topology.attach_building_actions(live, building))
        for name in (live, building):
            client.indices.refresh(index=name)
        yield client, topology, live, building
    finally:
        for name in (live, building):
            delete_test_index(client, name)


def test_rewrites_reach_the_building_index_and_reads_see_one_copy(building_plane):
    client, topology, live, building = building_plane

    hits = client.search(index=topology.read_alias(), body={"query": {"match_all": {}}})
    assert sorted(h["_id"] for h in hits["hits"]["hits"]) == ["f1_0", "f2_0"]

    client.update_by_query(
        index=topology.write_alias(),
        body={
            "query": {"term": {"file_uuid": "f1"}},
            "script": {"source": "ctx._source.accessible_user_ids = [1]", "lang": "painless"},
        },
        refresh=True,
    )
    client.delete_by_query(
        index=topology.write_alias(), body={"query": {"term": {"file_uuid": "f2"}}}, refresh=True
    )

    for name in (live, building):
        f1 = client.get(index=name, id="f1_0")["_source"]
        assert f1["accessible_user_ids"] == [1], f"the ACL revoke missed {name}"
        assert not client.exists(index=name, id="f2_0"), f"the erasure missed {name}"

    client.index(index=topology.write_alias(), id="f3_0", body={"file_uuid": "f3"}, refresh=True)
    assert client.exists(index=live, id="f3_0")
    assert not client.exists(index=building, id="f3_0")


def test_the_swap_moves_reads_and_keeps_the_old_index_for_rewrites(building_plane):
    from app.services.opensearch_service.alias_swap import apply_alias_actions

    client, topology, live, building = building_plane
    apply_alias_actions(client, topology.swap_actions(live, building))

    current = topology.describe(client)
    assert current.read_indices == (building,)
    assert current.write_index == building
    assert current.retained_indices == (live,)

    client.delete_by_query(
        index=topology.write_alias(), body={"query": {"term": {"file_uuid": "f1"}}}, refresh=True
    )
    assert not client.exists(index=live, id="f1_0"), "the retained index missed the erasure"

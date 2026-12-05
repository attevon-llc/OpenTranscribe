"""Two vector spaces side by side behind their own aliases and the global rewrite alias (#978 SM-A).

Pending wave run, against a REAL OpenSearch. The original family and two named spaces (384 and
768 dimensions) are created with the real action lists (``chunk_index_topology``) and the real
``alias_swap``:

- each family's topology is read from its own aliases and names only its own index;
- a read through one space's read alias never returns the other space's documents, and a kNN
  query of the wrong dimension against it is refused rather than answered;
- a rewrite (``update_by_query``) and an erasure (``delete_by_query``) through the ALL alias
  reach every space;
- a bulk ``index`` through the ALL alias fails loudly (it has no write index, by design);
- after ``all_alias_actions`` a plane that predates the alias is reachable through it too.
"""

from __future__ import annotations

import os
import uuid

import pytest
from opensearchpy.exceptions import RequestError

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

SMALL = "minilm-384-w128-aaaaaaaa"
LARGE = "mpnet-768-w128-bbbbbbbb"


@pytest.fixture
def families(monkeypatch: pytest.MonkeyPatch):
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.alias_swap import apply_alias_actions
    from app.services.search import chunk_index_topology as topology
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "the integration marker promised a reachable cluster"
    prefix = f"e2e-spaces-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", prefix)
    monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", f"{prefix}-read")
    indices = {
        None: (topology.versioned_index_name(1), 384),
        SMALL: (topology.versioned_index_name(1, space_key=SMALL), 384),
        LARGE: (topology.versioned_index_name(1, space_key=LARGE), 768),
    }
    try:
        for space, (name, dimension) in indices.items():
            create_test_index(client, name, index_admin._get_index_body_with_dimension(dimension))
            apply_alias_actions(client, topology.create_actions(name, space))
            client.index(
                index=name,
                id=f"{space or 'default'}_0",
                body={"file_uuid": f"f-{space or 'default'}", "accessible_user_ids": [1, 2]},
            )
            client.indices.refresh(index=name)
        yield client, topology, indices
    finally:
        for name, _ in indices.values():
            delete_test_index(client, name)


def test_each_family_reads_its_own_aliases_only(families):
    client, topology, indices = families
    for space, (name, _) in indices.items():
        current = topology.describe(client, space)
        assert current.live_index == name
        assert current.write_index == name
        assert current.rewrite_indices == (name,)
        hits = client.search(index=topology.read_alias(space), body={"query": {"match_all": {}}})
        assert [h["_id"] for h in hits["hits"]["hits"]] == [f"{space or 'default'}_0"]
    assert topology.list_versioned_indices(client, SMALL) == [indices[SMALL][0]]
    assert topology.list_versioned_indices(client) == [indices[None][0]]


def test_a_knn_query_of_the_wrong_dimension_is_refused_not_answered(families):
    client, topology, _ = families
    body = {"query": {"knn": {"embedding": {"vector": [0.1] * 768, "k": 1}}}}
    with pytest.raises(RequestError):
        client.search(index=topology.read_alias(SMALL), body=body)
    assert client.search(index=topology.read_alias(LARGE), body=body)["hits"]["hits"] is not None


def test_rewrites_and_erasures_through_the_all_alias_reach_every_space(families):
    client, topology, indices = families
    names = {space: name for space, (name, _) in indices.items()}
    client.update_by_query(
        index=topology.all_alias(),
        body={
            "query": {"match_all": {}},
            "script": {"source": "ctx._source.accessible_user_ids = [1]", "lang": "painless"},
        },
        refresh=True,
    )
    acls = {
        name: client.get(index=name, id=f"{space or 'default'}_0")["_source"]["accessible_user_ids"]
        for space, name in names.items()
    }
    assert acls == {name: [1] for name in names.values()}, "the ACL revoke missed a space"
    client.delete_by_query(
        index=topology.all_alias(), body={"query": {"match_all": {}}}, refresh=True
    )
    survivors = [
        name
        for space, name in names.items()
        if client.exists(index=name, id=f"{space or 'default'}_0")
    ]
    assert survivors == [], "the erasure missed a space"


def test_a_write_through_the_all_alias_fails_loudly(families):
    client, topology, _ = families
    with pytest.raises(RequestError):
        client.index(index=topology.all_alias(), id="x", body={"file_uuid": "x"})


def test_a_plane_that_predates_the_alias_joins_it_on_backfill(families):
    from app.services.opensearch_service.alias_swap import apply_alias_actions

    client, topology, indices = families
    old = indices[None][0]
    client.indices.delete_alias(index=old, name=topology.all_alias())
    members = client.indices.get_alias(name=topology.all_alias())
    assert old not in members
    apply_alias_actions(client, topology.all_alias_actions([old]))
    assert old in client.indices.get_alias(name=topology.all_alias())

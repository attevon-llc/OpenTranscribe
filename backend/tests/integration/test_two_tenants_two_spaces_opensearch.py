"""Two tenants on two embedding models, one cluster: each searches only its own space (#978 SM-B).

Pending wave run, against a REAL OpenSearch and the dev stack's Postgres. Org 1 is on a 384
dimension model in the original family, org 2 on a 768 dimension model in a named family; the
embedders are stand-ins that return a vector of their space's width. Documents are written
through the real indexing mixin (routed by the ``organization_id`` stamp) and read through the
real ``HybridSearchService``:

- each tenant's hybrid search returns only its own files;
- a kNN body never reaches the other space (the other dimension would be a 400, so a bypassed
  routing fails here as an error or as the wrong files);
- a space whose served model failed its check answers keyword-only while the other tenant's
  semantic search is unaffected.
"""

from __future__ import annotations

import os
import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.fixtures.space_handles import install_two_tenant_world

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH): routing needs a real cluster.",
    ),
]

USER = 7


@pytest.fixture
def cluster(monkeypatch: pytest.MonkeyPatch):
    from app.core.config import settings
    from app.services.opensearch_service import get_opensearch_client
    from app.services.opensearch_service.alias_swap import apply_alias_actions
    from app.services.search import chunk_index_topology as topology
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "the integration marker promised a reachable cluster"
    prefix = f"e2e-tenants-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(settings, "OPENSEARCH_CHUNKS_INDEX", prefix)
    monkeypatch.setattr(topology, "CHUNKS_ALIAS_NAME", f"{prefix}-read")
    tenants = install_two_tenant_world(monkeypatch, real_dimensions=True)
    # Real result sets need real tenant gates: no organization collections in play.
    monkeypatch.setattr(
        "app.services.collection_visibility.org_readable_collection_ids", lambda *a, **k: []
    )
    families = {None: (topology.versioned_index_name(1), 384)}
    families[tenants.mpnet_key] = (
        topology.versioned_index_name(1, space_key=tenants.mpnet_key),
        768,
    )
    try:
        for space, (name, dimension) in families.items():
            create_test_index(client, name, index_admin._get_index_body_with_dimension(dimension))
            apply_alias_actions(client, topology.create_actions(name, space))
        yield SimpleNamespace(client=client, topology=topology, tenants=tenants, families=families)
    finally:
        for name, _ in families.values():
            delete_test_index(client, name)


def _write(organization_id: int, file_uuid: str) -> None:
    from app.services.search.indexing.bulk import BulkIndexMixin

    chunks: list[dict[str, Any]] = [
        {
            "file_uuid": file_uuid,
            "file_id": abs(hash(file_uuid)) % 10_000,
            "chunk_index": 0,
            "content": "quarterly budget review",
            "embedding_text": "quarterly budget review",
            "title": file_uuid,
            "speaker": "A",
            "speakers": ["A"],
            "user_id": USER,
            "accessible_user_ids": [USER],
            "organization_id": organization_id,
            "language": "en",
            "start_time": 0.0,
            "end_time": 1.0,
        }
    ]
    BulkIndexMixin()._bulk_index_chunks(chunks, use_neural_pipeline=True)


def _search(organization_id: int):
    from app.services.search.hybrid_search_service import HybridSearchService

    return HybridSearchService().search(
        "budget", user_id=USER, organization_id=organization_id, search_mode="hybrid"
    )


@pytest.fixture
def populated(cluster):
    _write(1, "file-org1")
    _write(2, "file-org2")
    for name, _ in cluster.families.values():
        cluster.client.indices.refresh(index=name)
    return cluster


def test_each_tenants_search_returns_only_its_own_files(populated):
    one, two = _search(1), _search(2)

    assert [h.file_uuid for h in one.results] == ["file-org1"]
    assert [h.file_uuid for h in two.results] == ["file-org2"]


def test_documents_land_in_their_tenants_family_with_that_familys_stamp(populated):
    client, topology, tenants = populated.client, populated.topology, populated.tenants
    original = client.get(index=populated.families[None][0], id="file-org1_0")["_source"]
    named = client.get(index=populated.families[tenants.mpnet_key][0], id="file-org2_0")["_source"]

    assert original["embedding_space"] == "default" and len(original["embedding"]) == 384
    assert named["embedding_space"] == tenants.mpnet_key and len(named["embedding"]) == 768
    assert client.count(index=topology.all_alias())["count"] == 2


def test_a_failed_served_model_check_disables_only_that_space(populated, monkeypatch):
    from app.services.embeddings import registry

    monkeypatch.setattr(
        registry, "mismatched_spaces", lambda: {populated.tenants.mpnet_key: "not_served"}
    )

    broken, healthy = _search(2), _search(1)

    assert [h.file_uuid for h in broken.results] == ["file-org2"], "keyword search still works"
    assert broken._fell_back_to_bm25 is True
    assert [h.file_uuid for h in healthy.results] == ["file-org1"]
    assert healthy._fell_back_to_bm25 is False

"""Semantic recall survives the per-user access filter on a real OpenSearch (#1076 S2).

Tenant A owns a few files that answer the question in other words; tenant B owns far
more chunks than the kNN window (``SEARCH_RRF_WINDOW_SIZE``) that repeat the question
nearly verbatim. A semantic query as A must still return A's files.

A ``bool.filter`` around the ``neural`` clause is applied AFTER the ANN step: the window of ``k`` nearest chunks is all B's,
the filter empties it, and A's files vanish with no error. The fix
(#1076 S2) nests the filter in the clause (``neural.<field>.filter``); the cluster-free shape check is
``tests/unit/test_semantic_clause_carries_acl_filter_1076.py``.

Needs the engine's embeddings: the corpus and the query are embedded by the provider the app uses
in production (``tests/fixtures/search_embedder.py``), and the module FAILS with the reason when
the engine does not answer, never skips. Throwaway cluster only, never the shared dev one::

    OPENSEARCH_PORT=55691 pytest \\
        tests/integration/test_semantic_recall_under_acl_filter_opensearch.py \\
        -m integration -o addopts= -p no:xdist
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import pytest

from app.services.search.space_routing import resolve
from tests.fixtures.chunks_plane import point_chunks_plane
from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.fixtures.search_embedder import embed_in_place
from tests.fixtures.search_embedder import probe_app_embedder
from tests.fixtures.search_embedder import require_embedder

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xdist_group("semantic_acl_recall"),
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="Needs a throwaway OpenSearch (SKIP_OPENSEARCH, OPENSEARCH_PORT); see the module "
        "docstring.",
    ),
]

TENANT_A = 10761
TENANT_B = 10762
A_FILES = 5
# More than SEARCH_RRF_WINDOW_SIZE (500) so the whole kNN window can be B's.
B_CHUNKS = 1200
QUESTION = "how do we keep the team calm when the release deadline slips"
A_TEXT = "Our group stays steady and relaxed when the shipping date moves later than planned."
B_TEXT = "How do we keep the team calm when the release deadline slips? Case {n}."


def _doc(file_id: int, file_uuid: str, owner: int, n: int, text: str) -> dict[str, Any]:
    return {
        "file_id": -(file_id + 1),
        "file_uuid": file_uuid,
        "user_id": owner,
        "accessible_user_ids": [owner],
        "chunk_index": n,
        "content": text,
        "embedding_text": text,
        "title": f"Recording {file_uuid}",
        "speaker": "SPEAKER_00",
        "speakers": ["SPEAKER_00"],
        "language": "en",
        "doc_type": "chunk",
        "start_time": 0.0,
        "end_time": 30.0,
    }


@pytest.fixture(scope="module")
def two_tenant_index():
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "a cluster was reported reachable but no client was built"
    provider = require_embedder(probe_app_embedder())
    name = f"test_semantic_acl_{uuid.uuid4().hex[:12]}"
    try:
        create_test_index(
            client, name, index_admin._get_index_body_with_dimension(provider.spec.dimension)
        )
        rows = [(f"acl-a-{i}", TENANT_A, 0, A_TEXT) for i in range(A_FILES)]
        rows += [(f"acl-b-{n}", TENANT_B, 0, B_TEXT.format(n=n)) for n in range(B_CHUNKS)]
        docs = [
            _doc(file_id, file_uuid, owner, n, text)
            for file_id, (file_uuid, owner, n, text) in enumerate(rows)
        ]
        embed_in_place(provider, docs)
        actions: list[dict[str, Any]] = []
        for (file_uuid, _owner, n, _text), doc in zip(rows, docs, strict=True):
            actions += [{"index": {"_index": name, "_id": f"{file_uuid}_{n}"}}, doc]
        resp = client.bulk(body=actions, refresh=True, request_timeout=1800)
        assert not resp.get("errors"), "bulk seed reported errors"
        client.indices.forcemerge(index=name, max_num_segments=1, request_timeout=600)
        client.indices.refresh(index=name)
        yield client, name
    finally:
        delete_test_index(client, name)


def _semantic_files(user_id: int, client: Any, name: str, monkeypatch) -> list[str]:
    from app.core.config import settings
    from app.services.search import hybrid_search_service as hss
    from app.services.search.search_infra import ensure_fusion_pipeline

    point_chunks_plane(monkeypatch, name, client=client)
    monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", True)
    svc = hss.HybridSearchService()
    response = svc._search_with_collapse(
        query=QUESTION,
        search_query=QUESTION,
        filters=svc._build_filters(user_id, None, None, None, None),
        page=1,
        page_size=50,
        sort_by="relevance",
        sort_order="desc",
        search_mode="semantic",
        filters_applied={},
        start_time=time.time(),
        has_speaker_filter=False,
        use_neural=True,
        search_pipeline=ensure_fusion_pipeline(),
        space=resolve(None),
    )
    return [hit.file_uuid for hit in response.results]


def test_the_other_tenant_never_appears(two_tenant_index, monkeypatch):
    client, name = two_tenant_index
    files = _semantic_files(TENANT_A, client, name, monkeypatch)
    assert [f for f in files if f.startswith("acl-b-")] == []


def test_semantic_query_returns_all_of_the_callers_files(two_tenant_index, monkeypatch):
    client, name = two_tenant_index
    files = _semantic_files(TENANT_A, client, name, monkeypatch)
    assert {f"acl-a-{i}" for i in range(A_FILES)} <= set(files)

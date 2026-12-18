"""The files total is stable across pages and every counted file is reachable (#1076 SQ-P).

Plan section 9.1 and 9.6, on a real OpenSearch with a seeded 2,000-file corpus (more than the
page-1 over-fetch window, so a total derived from the window would grow while paging):

* keyword: ``total_files`` equals the ground truth (a ``terms`` count over the same query) on
  every page, and the union of all pages is exactly that set, with no duplicate;
* the same with ``SEARCH_MAX_OVERFETCH`` below the match count: the total still counts every
  match, ``results_capped`` is set and the pages walk exactly ``reachable_files`` files;
* hybrid (needs the engine's embeddings, ``tests/fixtures/search_embedder.py``; it FAILS with the
  reason without them, never skips): the total is identical on every page, is at least the
  keyword ground truth, and is flagged as an estimate.

The unit-level twin is ``tests/unit/search/test_search_total_stable_across_pages.py``. Run against a
throwaway cluster, never the shared dev one::

    OPENSEARCH_PORT=55691 pytest \\
        tests/integration/test_total_stable_across_pages_opensearch.py -m integration \\
        -o addopts= -p no:xdist
"""

from __future__ import annotations

import os
import time
import uuid
from typing import Any

import pytest

from tests.fixtures.chunks_plane import point_chunks_plane
from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index
from tests.fixtures.search_embedder import embed_in_place
from tests.fixtures.search_embedder import probe_app_embedder
from tests.fixtures.search_embedder import require_embedder

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xdist_group("search_total_stable"),
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH). Start a throwaway cluster and "
        "export OPENSEARCH_PORT — see the module docstring.",
    ),
]

USER_ID = 1076
PAGE_SIZE = 20
N_FILES = 2000
CHUNKS_PER_FILE = 2
#: One file in three mentions the query word, so ~667 files match: past the page-1 window (200).
QUERY = "quarterly"


def _docs() -> list[tuple[str, dict[str, Any]]]:
    docs = []
    for f in range(N_FILES):
        file_uuid = f"tot-{f:05d}"
        base = {
            "file_id": -(f + 1),
            "file_uuid": file_uuid,
            "user_id": USER_ID,
            "accessible_user_ids": [USER_ID],
            "title": f"Meeting {f}",
            "speakers": ["Alice Park"],
            "language": "en",
            "content_type": "audio/mpeg",
            "upload_time": f"2026-0{1 + f % 9}-1{f % 10}T00:00:00Z",
            "doc_type": "chunk",
        }
        for n in range(CHUNKS_PER_FILE):
            word = QUERY if f % 3 == 0 and n == 0 else "weekly"
            text = f"The {word} review covered the plan and the numbers for team {f}."
            docs.append(
                (
                    f"{file_uuid}_{n}",
                    {
                        **base,
                        "chunk_index": n,
                        "content": text,
                        "embedding_text": text,
                        "speaker": "Alice Park",
                        "start_time": n * 30.0,
                        "end_time": n * 30.0 + 30.0,
                    },
                )
            )
    return docs


@pytest.fixture(scope="module")
def embedder():
    """The app's embedder, or why it cannot embed: the keyword tests need neither."""
    return probe_app_embedder()


@pytest.fixture
def hybrid_ready(embedder):
    """The embedder for a hybrid test; fails with the reason rather than skipping."""
    return require_embedder(embedder)


@pytest.fixture(scope="module")
def corpus(embedder):
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "SKIP_OPENSEARCH said a cluster was reachable but it is not"
    name = f"test_total_stable_{uuid.uuid4().hex[:12]}"
    try:
        provider = embedder[0]
        dimension = provider.spec.dimension if provider is not None else 384
        create_test_index(client, name, index_admin._get_index_body_with_dimension(dimension))
        docs = _docs()
        if provider is not None:
            embed_in_place(provider, [doc for _, doc in docs])
        actions: list[dict[str, Any]] = []
        for doc_id, doc in docs:
            actions += [{"index": {"_index": name, "_id": doc_id}}, doc]
        resp = client.bulk(body=actions, refresh=True, request_timeout=600)
        assert not resp.get("errors"), "bulk seed reported errors"
        client.indices.forcemerge(index=name, max_num_segments=1, request_timeout=600)
        client.indices.refresh(index=name)
        yield client, name
    finally:
        delete_test_index(client, name)


@pytest.fixture
def wired(corpus, embedder, monkeypatch):
    from app.core.config import settings

    client, name = corpus
    point_chunks_plane(monkeypatch, name, client=client)
    monkeypatch.setattr(settings, "OPENSEARCH_NEURAL_SEARCH_ENABLED", embedder[0] is not None)
    return client, name


def _search(page: int, *, neural: bool = False):
    from app.services.search.hybrid_search_service import HybridSearchService
    from app.services.search.search_infra import ensure_fusion_pipeline
    from app.services.search.space_routing import resolve

    service = HybridSearchService()
    return service._search_with_collapse(
        query=QUERY,
        search_query=QUERY,
        filters=service._build_filters(USER_ID, None, None, None, None),
        page=page,
        page_size=PAGE_SIZE,
        sort_by="relevance",
        sort_order="desc",
        search_mode="hybrid" if neural else "keyword",
        filters_applied={},
        start_time=time.time(),
        has_speaker_filter=False,
        use_neural=neural,
        search_pipeline=ensure_fusion_pipeline() if neural else "unused",
        space=resolve(None),
    )


def _ground_truth(client, index: str) -> set[str]:
    resp = client.search(
        index=index,
        body={
            "size": 0,
            "query": {"match": {"content": QUERY}},
            "aggs": {"files": {"terms": {"field": "file_uuid", "size": N_FILES}}},
        },
    )
    return {b["key"] for b in resp["aggregations"]["files"]["buckets"]}


def test_the_keyword_total_is_exact_on_every_page_and_every_file_is_reachable(wired):
    client, name = wired
    truth = _ground_truth(client, name)
    assert len(truth) > 200, "the corpus must exceed the page-1 over-fetch window"

    first = _search(1)
    pages = [first] + [_search(n) for n in range(2, first.total_pages + 1)]
    seen = [h.file_uuid for p in pages for h in p.results]

    assert {p.total_files for p in pages} == {len(truth)}
    assert first.total_files_estimated is False
    assert len(seen) == len(set(seen)), "a file appeared on two pages"
    assert set(seen) == truth


def test_a_list_past_the_cap_counts_every_match_and_walks_the_cap(wired, monkeypatch):
    from app.core.config import settings

    client, name = wired
    truth = _ground_truth(client, name)
    monkeypatch.setattr(settings, "SEARCH_MAX_OVERFETCH", 200)

    first = _search(1)
    pages = [first] + [_search(n) for n in range(2, first.total_pages + 1)]
    seen = [h.file_uuid for p in pages for h in p.results]

    assert first.total_files == len(truth)
    assert first.results_capped is True
    assert first.reachable_files == 200
    assert len(seen) == len(set(seen)) == 200


def test_the_hybrid_total_is_the_same_on_every_page(wired, hybrid_ready):
    client, name = wired
    truth = _ground_truth(client, name)

    first = _search(1, neural=True)
    totals = {_search(n, neural=True).total_files for n in (1, 3, 8, first.total_pages)}

    assert totals == {first.total_files}
    assert first.total_files >= len(truth)
    assert first.total_files_estimated is True

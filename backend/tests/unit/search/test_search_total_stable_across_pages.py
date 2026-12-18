"""The files total is the same on every page, and the reachable cap is stated (#1076 SQ-P, 9.1).

Before: ``total_files`` was the length of the in-memory window, and that window grows with the
page number (the keyword over-fetch, the hybrid BM25 backfill), so page 1 said "100 files" and
page 10 said "150". Now the keyword total is the BM25 body's own ``size: 0`` cardinality and the
hybrid total adds the fused window's files that the BM25 query does not match, both of which do
not depend on the page. A list longer than ``SEARCH_MAX_OVERFETCH`` says so instead of capping in
silence. The real-engine side is ``tests/integration/test_total_stable_across_pages_opensearch.py``.
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.core.config import settings
from app.services.search import hybrid_search_service as hss
from app.services.search.search_types import SearchResponse
from tests.fixtures.space_handles import ServerSideProvider
from tests.fixtures.space_handles import original_space

pytestmark = [pytest.mark.unit]

PAGE_SIZE = 10
BM25_FILES = 250
#: Files of the fused window: eight keyword files and three the BM25 query does not match.
WINDOW = [f"file-{i:03d}" for i in range(8)] + ["sem-0", "sem-1", "sem-2"]
SEMANTIC_ONLY = 3


def _source(uuid: str) -> dict[str, Any]:
    return {"file_uuid": uuid, "title": uuid, "language": "en", "upload_time": "2026-01-01"}


def _bm25_uuids() -> list[str]:
    return [f"file-{i:03d}" for i in range(BM25_FILES)]


class _FakeOpenSearch:
    """Answers the fused body, the BM25 collapse with its aggregations, segments and highlights."""

    def __init__(self, *, starved: bool = False) -> None:
        self.bodies: list[dict[str, Any]] = []
        self.starved = starved

    def count(self, index=None, body=None):
        return {"count": 0 if self.starved else BM25_FILES}

    def search(self, index=None, body=None, params=None):
        body = body or {}
        self.bodies.append(body)
        query = body.get("query", {})
        if "hybrid" in query or (self.starved and "collapse" in body and "neural" in str(query)):
            hits = [
                {
                    "_score": 1.0 - n * 0.01,
                    "_source": _source(uuid),
                    "inner_hits": {
                        "segments": {
                            "hits": {
                                "total": {"value": 1},
                                "hits": [
                                    {
                                        "_id": f"{uuid}_0",
                                        "_score": 1.0 - n * 0.01,
                                        "_source": {"content": "budget", "chunk_index": 0},
                                        "highlight": {"content": ["<mark>budget</mark>"]},
                                    }
                                ],
                            }
                        }
                    },
                }
                for n, uuid in enumerate(WINDOW[: body["size"]])
            ]
            return {"hits": {"hits": hits}}
        if "collapse" in body:
            uuids = [] if self.starved else _bm25_uuids()
            aggs: dict[str, Any] = {"total_files": {"value": len(uuids)}}
            window = body.get("aggs", {}).get("window_files")
            if window is not None:
                listed = window["filter"]["terms"]["file_uuid"]
                aggs["window_files"] = {
                    "doc_count": 1,
                    "files": {"value": len(set(listed) & set(uuids))},
                }
            hits = [{"_score": 10.0 - n * 0.01, "_source": _source(u)} for n, u in enumerate(uuids)]
            return {"hits": {"hits": hits[: body["size"]]}, "aggregations": aggs}
        if "files" in body.get("aggs", {}):
            uuids = next(
                f["terms"]["file_uuid"]
                for f in body["query"]["bool"]["filter"]
                if "file_uuid" in f.get("terms", {})
            )
            buckets = [
                {
                    "key": u,
                    "doc_count": 1,
                    "segments": {
                        "hits": {
                            "hits": [
                                {
                                    "_id": f"{u}_0",
                                    "_score": 5.0,
                                    "_source": {"content": "budget", "chunk_index": 0},
                                }
                            ]
                        }
                    },
                }
                for u in uuids
            ]
            return {"hits": {"hits": []}, "aggregations": {"files": {"buckets": buckets}}}
        if "highlight" in body:
            ids = next(f["ids"]["values"] for f in body["query"]["bool"]["filter"] if "ids" in f)
            return {"hits": {"hits": [{"_id": i, "highlight": {}} for i in ids]}}
        raise AssertionError(f"unexpected request body: {body}")


def _install(monkeypatch, client: _FakeOpenSearch) -> _FakeOpenSearch:
    monkeypatch.setattr(hss, "get_opensearch_client", lambda: client)
    monkeypatch.setattr(hss.HybridSearchService, "_get_neural_model_id", lambda self: "m")
    return client


@pytest.fixture
def fake(monkeypatch) -> _FakeOpenSearch:
    return _install(monkeypatch, _FakeOpenSearch())


def _search(page: int, *, neural: bool) -> SearchResponse:
    return hss.HybridSearchService()._search_with_collapse(
        query="budget",
        search_query="budget",
        filters=[{"terms": {"accessible_user_ids": [7]}}],
        page=page,
        page_size=PAGE_SIZE,
        sort_by="relevance",
        sort_order="desc",
        search_mode="hybrid" if neural else "keyword",
        filters_applied={},
        start_time=time.time(),
        has_speaker_filter=False,
        use_neural=neural,
        search_pipeline="p",
        space=original_space(ServerSideProvider()),
    )


@pytest.mark.parametrize("neural", [False, True], ids=["keyword", "hybrid"])
def test_the_files_total_is_the_same_on_every_page(fake, neural):
    totals = {_search(page, neural=neural).total_files for page in (1, 5, 10, 20, 25)}

    assert totals == {BM25_FILES + (SEMANTIC_ONLY if neural else 0)}


def test_a_keyword_total_is_exact_and_a_hybrid_total_is_an_estimate(fake):
    assert _search(1, neural=False).total_files_estimated is False
    assert _search(1, neural=True).total_files_estimated is True


def test_every_page_of_the_total_is_reachable_when_under_the_cap(fake):
    first = _search(1, neural=True)
    pages = [first] + [_search(n, neural=True) for n in range(2, first.total_pages + 1)]

    seen = [h.file_uuid for p in pages for h in p.results]
    assert first.total_pages == -(-(BM25_FILES + SEMANTIC_ONLY) // PAGE_SIZE)
    assert len(seen) == len(set(seen)) == BM25_FILES + SEMANTIC_ONLY
    assert first.results_capped is False
    assert first.reachable_files == first.total_files


def test_a_list_longer_than_the_cap_states_the_cap(fake, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_MAX_OVERFETCH", 100)

    first = _search(1, neural=False)
    last = _search(first.total_pages, neural=False)

    assert first.total_files == BM25_FILES, "the total still counts every match"
    assert first.results_capped is True
    assert first.reachable_files == 100
    assert first.total_pages == 100 // PAGE_SIZE
    assert len(last.results) == PAGE_SIZE, "the last reachable page is full"


def test_a_starved_neural_window_does_not_grow_with_the_page(monkeypatch):
    client = _install(monkeypatch, _FakeOpenSearch(starved=True))

    first = _search(1, neural=True)
    deep = _search(30, neural=True)

    sizes = [b["size"] for b in client.bodies if "collapse" in b and "neural" in str(b["query"])]
    assert len(set(sizes)) == 1, sizes
    assert first.total_files == deep.total_files == len(WINDOW)

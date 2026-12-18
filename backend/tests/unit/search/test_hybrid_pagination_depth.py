"""The fused hybrid window is the hybrid query's documented ``pagination_depth`` (#1076 SQ-P, 9.1).

It used to be sized by hand through the request ``size`` alone (OpenSearch then takes each
subquery's depth from ``from + size``). The hybrid query documents ``pagination_depth`` as
the per-shard, per-subquery depth, independent of the page. By default it is the page-1
over-fetch the window always had, so ranking does not move; ``SEARCH_HYBRID_PAGINATION_DEPTH``
sets it for a measured arm. Either way it stays the same on every page (#1079).
"""

from __future__ import annotations

import time
from typing import Any

import pytest

from app.core.config import settings
from app.services.search import hybrid_search_service as hss
from tests.fixtures.space_handles import ServerSideProvider
from tests.fixtures.space_handles import original_space

pytestmark = [pytest.mark.unit]

PAGE_SIZE = 20


class _Recorder:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def count(self, index=None, body=None):
        return {"count": 5}

    def search(self, index=None, body=None, params=None):
        self.bodies.append(body or {})
        return {"hits": {"hits": []}, "aggregations": {"total_files": {"value": 0}}}


@pytest.fixture
def recorder(monkeypatch) -> _Recorder:
    client = _Recorder()
    monkeypatch.setattr(hss, "get_opensearch_client", lambda: client)
    monkeypatch.setattr(hss.HybridSearchService, "_get_neural_model_id", lambda self: "m")
    return client


def _hybrid_body(recorder: _Recorder, page: int) -> dict[str, Any]:
    hss.HybridSearchService()._search_with_collapse(
        query="budget",
        search_query="budget",
        filters=[],
        page=page,
        page_size=PAGE_SIZE,
        sort_by="relevance",
        sort_order="desc",
        search_mode="hybrid",
        filters_applied={},
        start_time=time.time(),
        has_speaker_filter=False,
        use_neural=True,
        search_pipeline="p",
        space=original_space(ServerSideProvider()),
    )
    return next(b for b in reversed(recorder.bodies) if "hybrid" in b.get("query", {}))


def test_the_fused_window_is_sent_as_pagination_depth(recorder):
    body = _hybrid_body(recorder, 1)

    assert body["query"]["hybrid"]["pagination_depth"] == PAGE_SIZE * 10
    assert body["size"] == body["query"]["hybrid"]["pagination_depth"]


def test_the_depth_is_the_same_on_every_page(recorder):
    depths = {_hybrid_body(recorder, p)["query"]["hybrid"]["pagination_depth"] for p in (1, 9)}

    assert depths == {PAGE_SIZE * 10}


def test_the_knob_sets_the_depth(recorder, monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_HYBRID_PAGINATION_DEPTH", 600)

    body = _hybrid_body(recorder, 3)

    assert body["query"]["hybrid"]["pagination_depth"] == 600
    assert body["size"] == 600

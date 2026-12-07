"""SQ-R arms 1 (summary source) and 3 (file-level score): file scores change only when a knob is on.

The score terms are in RRF units, so they apply to a fused hybrid response only. The summary
plane is read through ``search_summary_plane`` (which routes by tenant) with the search's own
filters, and not at all while the knob is off.
"""

from __future__ import annotations

import math
import time
from typing import Any
from typing import cast

import pytest

from app.core.config import Settings
from app.core.config import settings
from app.services.search import file_rerank
from app.services.search import hybrid_search_service as hss
from app.services.search import search_infra
from app.services.search.search_types import SearchHit
from tests.fixtures.space_handles import ServerSideProvider
from tests.fixtures.space_handles import original_space

pytestmark = [pytest.mark.unit, pytest.mark.usefixtures("fake_text_engine")]

K = 30


def _hit(file_uuid: str, score: float, occurrences: int = 1) -> SearchHit:
    return SearchHit(
        file_uuid=file_uuid,
        file_id=1,
        title=file_uuid,
        speakers=[],
        tags=[],
        upload_time="",
        language="en",
        relevance_score=score,
        total_occurrences=occurrences,
    )


class _Service:
    """Stands in for the summary plane: a fixed ranking, and a record of what was asked."""

    def __init__(self, ranked: list[str]) -> None:
        self.ranked = ranked
        self.calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def search_summary_plane(self, *args: Any, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
        self.calls.append((args, kwargs))
        return [{"file_uuid": u} for u in self.ranked], len(self.ranked)


def _rerank(service: _Service, **filters: Any) -> file_rerank.FileRerank | None:
    return file_rerank.build_file_rerank(
        cast(hss.HybridSearchService, service), "budget", 7, organization_id=3, **filters
    )


def test_both_knobs_off_builds_no_reranker_and_reads_no_summary_plane() -> None:
    service = _Service(["a"])
    assert file_rerank.file_score_arms() is None
    assert _rerank(service) is None
    assert service.calls == []


def test_beta_adds_the_log_of_the_matching_chunk_count(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_FILE_SCORE_BETA", 0.005)
    service = _Service([])
    rerank = _rerank(service)
    assert rerank is not None
    one_lucky_chunk, many_chunks = _hit("a", 0.0300, 1), _hit("b", 0.0290, 12)
    rerank([one_lucky_chunk, many_chunks])
    assert one_lucky_chunk.relevance_score == pytest.approx(0.0300 + 0.005 * math.log(2))
    assert many_chunks.relevance_score == pytest.approx(0.0290 + 0.005 * math.log(13))
    assert many_chunks.relevance_score > one_lucky_chunk.relevance_score
    assert service.calls == [], "beta alone must not cost a summary-plane request"


def test_the_summary_rank_is_a_third_rrf_term(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "SEARCH_SUMMARY_RRF_WEIGHT", 1.0)
    service = _Service(["b", "a"])
    rerank = _rerank(service)
    assert rerank is not None
    a, b, c = _hit("a", 0.03), _hit("b", 0.03), _hit("c", 0.03)
    rerank([a, b, c])
    assert b.relevance_score == pytest.approx(0.03 + 1 / (K + 1))
    assert a.relevance_score == pytest.approx(0.03 + 1 / (K + 2))
    assert c.relevance_score == 0.03, "a file absent from the summary list is untouched"


def test_the_summary_read_carries_the_tenant_the_query_and_the_search_filters(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SEARCH_SUMMARY_RRF_WEIGHT", 1.0)
    service = _Service([])
    rerank = _rerank(service, speakers=["Ada"], exclude_file_uuids=["gone"])
    assert rerank is not None
    rerank([_hit("a", 0.03)])
    (args, kwargs) = service.calls[0]
    assert args == ("budget", 7)
    assert kwargs == {
        "organization_id": 3,
        "page": 1,
        "page_size": file_rerank.SUMMARY_RANK_DEPTH,
        "speakers": ["Ada"],
        "exclude_file_uuids": ["gone"],
    }


def test_the_displayed_percent_follows_the_adjusted_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "SEARCH_FILE_SCORE_BETA", 0.05)
    rerank = _rerank(_Service([]))
    assert rerank is not None
    low, high = _hit("low", 0.03, 1), _hit("high", 0.02, 20)
    low.relevance_percent, high.relevance_percent = 99, 20
    rerank([low, high])
    assert high.relevance_percent > low.relevance_percent


@pytest.mark.parametrize("name", ["SEARCH_FILE_SCORE_BETA", "SEARCH_SUMMARY_RRF_WEIGHT"])
def test_a_negative_term_is_refused(name: str) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match=name):
        Settings(**{name: -0.1})


# -- wiring: the reranker runs on a fused response, once, before the backfill -------------------


class _Client:
    """A cluster stand-in that answers every search with two fused file groups."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _group(file_uuid: str, score: float, total: int) -> dict[str, Any]:
        segment = {"_id": f"{file_uuid}_0", "_score": score, "_source": {"content": "budget plan"}}
        return {
            "_id": f"{file_uuid}_0",
            "_score": score,
            "_source": {"file_uuid": file_uuid, "title": file_uuid, "upload_time": ""},
            "inner_hits": {"segments": {"hits": {"total": {"value": total}, "hits": [segment]}}},
        }

    def search(self, index=None, body=None, params=None) -> dict[str, Any]:
        self.calls.append({"body": body, "params": params or {}})
        groups = [self._group("few", 0.0300, 1), self._group("many", 0.0295, 9)]
        if "aggs" in (body or {}):  # the keyword path's second request: segments per file
            buckets = [
                {
                    "key": g["_source"]["file_uuid"],
                    "doc_count": g["inner_hits"]["segments"]["hits"]["total"]["value"],
                    "segments": {"hits": g["inner_hits"]["segments"]["hits"]},
                }
                for g in groups
            ]
            return {"hits": {"hits": groups}, "aggregations": {"files": {"buckets": buckets}}}
        return {"hits": {"hits": groups}}

    def count(self, index=None, body=None) -> dict[str, Any]:
        return {"count": 1}


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch) -> _Client:
    cl = _Client()
    monkeypatch.setattr(hss, "get_opensearch_client", lambda: cl)
    monkeypatch.setattr(
        hss.HybridSearchService, "_get_neural_model_id", lambda self: "model-under-test"
    )
    monkeypatch.setattr(search_infra, "ensure_search_pipeline_exists", lambda fusion=None: True)
    monkeypatch.setattr(hss.HybridSearchService, "_field_options", lambda self, f, s: None)
    return cl


def _collapse(
    rerank: file_rerank.FileRerank | None, *, use_neural: bool = True, sort_by: str = "relevance"
) -> list[str]:
    result = hss.HybridSearchService()._search_with_collapse(
        query="budget",
        search_query="budget",
        filters=[],
        page=1,
        page_size=10,
        sort_by=sort_by,
        sort_order="desc",
        search_mode="hybrid",
        filters_applied={},
        start_time=time.time(),
        has_speaker_filter=False,
        use_neural=use_neural,
        search_pipeline="pipeline",
        space=original_space(ServerSideProvider()),
        file_rerank=rerank,
    )
    return [h.file_uuid for h in result.results]


def _boost_many(grouped: list[SearchHit]) -> None:
    for hit in grouped:
        if hit.file_uuid == "many":
            hit.relevance_score += 1.0


def test_a_fused_response_is_reranked_before_it_is_sorted(client: _Client) -> None:
    assert _collapse(None) == ["few", "many"]
    assert _collapse(_boost_many) == ["many", "few"]


def test_a_keyword_only_response_is_not_reranked(client: _Client) -> None:
    assert _collapse(_boost_many, use_neural=False) == ["few", "many"]


def test_search_hands_the_reranker_down_only_when_a_knob_is_on(
    client: _Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[Any] = []

    def _capture(self: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["file_rerank"])
        return self._empty_response(kwargs["query"], kwargs["page"], kwargs["page_size"])

    monkeypatch.setattr(hss.HybridSearchService, "_search_with_collapse", _capture)
    monkeypatch.setattr(
        hss.HybridSearchService,
        "_generate_query_embedding",
        lambda self, query, mode, space: (None, True, True),
    )
    monkeypatch.setattr(hss, "_ensure_infrastructure", lambda fusion=None: "pipeline")
    service = hss.HybridSearchService()

    service.search("budget", user_id=7)
    monkeypatch.setattr(settings, "SEARCH_FILE_SCORE_BETA", 0.01)
    service.search("budget", user_id=7)
    service.search("budget", user_id=7, sort_by="upload_time")
    service.search("", user_id=7)

    assert seen[0] is None
    assert callable(seen[1])
    assert seen[2] is None, "a date sort is not a relevance order"
    assert seen[3] is None, "a browse has no relevance to adjust"

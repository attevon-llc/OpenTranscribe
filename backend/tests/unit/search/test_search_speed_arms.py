"""The speed arms are knobs that default to the behaviour before them (#1076 SQ-P, plan 9.2).

Each arm is measured later by the coordinator on a stack; here each is proved to do what its
name says when on, and nothing when off.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from opensearchpy.exceptions import RequestError
from prometheus_client import REGISTRY

from app.core.config import settings
from app.services.embeddings.types import EmbeddingSpec
from app.services.embeddings.types import ProviderHealth
from app.services.search import facets
from app.services.search import hybrid_search_service as hss
from app.services.search import index_tuning
from app.services.search import search_profile
from app.services.search import semantic_clause
from app.services.search.collapse_bodies import _build_collapsed_search_body
from tests.fixtures.space_handles import ServerSideProvider
from tests.fixtures.space_handles import original_space

pytestmark = [pytest.mark.unit]


# --- request cache on the size-0 facet and count requests ---------------------------------


class _CacheRecorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def search(self, index=None, body=None, params=None, **kwargs):
        self.calls.append({"params": params or {}, **kwargs})
        return {"hits": {"total": {"value": 3}}, "aggregations": {}}


@pytest.mark.parametrize("on", [True, False])
def test_the_count_sends_the_request_cache_knob(monkeypatch, on):
    client = _CacheRecorder()
    monkeypatch.setattr(hss, "get_opensearch_client", lambda: client)
    monkeypatch.setattr(hss, "_ensure_infrastructure", lambda fusion=None: "p")
    monkeypatch.setattr(settings, "SEARCH_REQUEST_CACHE", on)

    hss.HybridSearchService().count_matches("budget", user_id=7)

    # On is the index default for a size-0 request, so the request is the one it always was.
    assert client.calls[-1]["params"] == ({} if on else {"request_cache": "false"})


@pytest.mark.parametrize("on", [True, False])
def test_the_facets_send_the_request_cache_knob(monkeypatch, on):
    client = _CacheRecorder()
    monkeypatch.setattr(facets._client, "opensearch_client", client)
    monkeypatch.setattr(facets, "_chunks_index_verified", lambda c, i: True)
    monkeypatch.setattr(settings, "SEARCH_REQUEST_CACHE", on)

    facets.get_facets("budget", user_id=7)

    assert client.calls[-1]["request_cache"] is on


# --- the hybrid BM25 leg on content.exact only --------------------------------------------


class _Service(hss.HybridSearchService):
    def _bm25_leg_is_starved(self, *a, **k) -> bool:
        return False

    def _model_id_for(self, space) -> str:
        return "m"

    def _field_options(self, filters, space):
        return None


def _hybrid_leg(monkeypatch, exact_only: bool) -> tuple[str, dict[str, Any]]:
    monkeypatch.setattr(settings, "SEARCH_HYBRID_BM25_EXACT_ONLY", exact_only)
    body, _ = _build_collapsed_search_body(
        _Service(), "budget", [], 1, 20, False, True, space=original_space(ServerSideProvider())
    )
    return str(body["query"]["hybrid"]["queries"][0]), body["highlight"]["fields"]


def test_the_hybrid_bm25_leg_keeps_both_content_fields_by_default(monkeypatch):
    leg, highlight = _hybrid_leg(monkeypatch, False)

    assert "'content^3'" in leg and "'content.exact^2'" in leg
    assert "content" in highlight


def test_the_exact_only_arm_queries_and_highlights_content_exact_alone(monkeypatch):
    leg, highlight = _hybrid_leg(monkeypatch, True)

    assert "'content.exact^3'" in leg and "'content^3'" not in leg
    assert "content.exact" in highlight and "content" not in highlight


# --- profile -----------------------------------------------------------------------------


def test_profile_is_added_only_when_the_knob_is_on(monkeypatch):
    assert "profile" not in search_profile.profiled({"size": 1})
    monkeypatch.setattr(settings, "SEARCH_PROFILE", True)
    assert search_profile.profiled({"size": 1})["profile"] is True


def test_the_profile_log_carries_the_wall_time_beside_the_profiled_time(caplog):
    response = {
        "took": 40,
        "profile": {
            "shards": [
                {
                    "searches": [{"query": [{"time_in_nanos": 2_000_000}]}],
                    "fetch": [{"time_in_nanos": 1_000_000}],
                }
            ]
        },
    }
    with caplog.at_level(logging.INFO, logger=search_profile.logger.name):
        search_profile.log_profile(response, 350.0, keyword=False)

    line = caplog.records[-1].getMessage()
    assert "shard query=2.0ms" in line and "fetch=1.0ms" in line
    assert "took=40ms" in line and "wall=350.0ms" in line


# --- index tuning ------------------------------------------------------------------------


class _IndexAdmin:
    def __init__(self, eager: bool = False, distinct: str | None = None) -> None:
        self.mapping = {
            "language": {"type": "keyword", "ignore_above": 32, "eager_global_ordinals": eager},
            "content_type": {"type": "keyword"},
        }
        self.settings: dict[str, Any] = {}
        if distinct is not None:
            self.settings[index_tuning.DISTINCT_GROUPS_SETTING] = distinct
        self.put_mappings: list[dict[str, Any]] = []
        self.put_settings_calls: list[dict[str, Any]] = []
        self.refuse_settings = False

    def get_mapping(self, index):
        return {index: {"mappings": {"properties": self.mapping}}}

    def put_mapping(self, index, body):
        self.put_mappings.append(body)

    def get_settings(self, index, params=None):
        return {index: {"settings": dict(self.settings)}}

    def put_settings(self, index, body):
        if self.refuse_settings:
            raise RequestError(400, "illegal_argument_exception", {})
        self.put_settings_calls.append(body)


class _Client:
    def __init__(self, admin: Any) -> None:
        self.indices = admin


def test_unset_knobs_leave_the_index_alone():
    touched: list[str] = []

    class _Spy:
        def __getattr__(self, name):
            touched.append(name)
            raise AssertionError(f"an unset knob must not touch the index ({name})")

    index_tuning.apply_index_tuning(_Client(_Spy()), "chunks_v6_0001")

    assert touched == []


def test_a_knob_set_to_its_current_value_writes_nothing(monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_EAGER_GLOBAL_ORDINALS", False)
    monkeypatch.setattr(settings, "SEARCH_HYBRID_DISTINCT_GROUPS", False)
    admin = _IndexAdmin()

    index_tuning.apply_index_tuning(_Client(admin), "chunks_v6_0001")

    assert admin.put_mappings == [] and admin.put_settings_calls == []


def test_eager_ordinals_on_keeps_every_other_field_parameter(monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_EAGER_GLOBAL_ORDINALS", True)
    admin = _IndexAdmin()

    index_tuning.apply_index_tuning(_Client(admin), "chunks_v6_0001")

    assert admin.put_mappings == [
        {
            "properties": {
                "language": {"type": "keyword", "ignore_above": 32, "eager_global_ordinals": True},
                "content_type": {"type": "keyword", "eager_global_ordinals": True},
            }
        }
    ]


def test_turning_eager_ordinals_off_again_reverts_only_the_tuned_field(monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_EAGER_GLOBAL_ORDINALS", False)
    admin = _IndexAdmin(eager=True)

    index_tuning.apply_index_tuning(_Client(admin), "chunks_v6_0001")

    assert admin.put_mappings == [
        {
            "properties": {
                "language": {"type": "keyword", "ignore_above": 32, "eager_global_ordinals": False}
            }
        }
    ]


def test_distinct_groups_is_written_only_when_it_differs(monkeypatch):
    monkeypatch.setattr(settings, "SEARCH_HYBRID_DISTINCT_GROUPS", True)
    admin = _IndexAdmin()
    index_tuning.apply_index_tuning(_Client(admin), "i")
    assert admin.put_settings_calls == [{index_tuning.DISTINCT_GROUPS_SETTING: True}]

    already = _IndexAdmin(distinct="true")
    index_tuning.apply_index_tuning(_Client(already), "i")
    assert already.put_settings_calls == []


def test_a_cluster_that_refuses_the_setting_keeps_serving(monkeypatch, caplog):
    monkeypatch.setattr(settings, "SEARCH_HYBRID_DISTINCT_GROUPS", True)
    admin = _IndexAdmin()
    admin.refuse_settings = True

    with caplog.at_level(logging.WARNING, logger=index_tuning.logger.name):
        index_tuning.apply_index_tuning(_Client(admin), "i")

    assert admin.put_settings_calls == []
    assert index_tuning.DISTINCT_GROUPS_SETTING in caplog.records[-1].getMessage()


# --- query-vector cache hit rate ---------------------------------------------------------


class _Provider:
    server_side = False

    def __init__(self) -> None:
        self.calls = 0
        self.spec = EmbeddingSpec("m", None, 2, 128, "cosinesimil", "remote")

    def embed_query(self, text: str) -> list[float]:
        self.calls += 1
        return [0.1, 0.2]

    def embed_documents(self, texts: Any) -> list[list[float]]:
        return [[0.1, 0.2] for _ in texts]

    def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, detail="")


def _cache_count(result: str) -> float:
    return REGISTRY.get_sample_value("search_query_vector_cache_total", {"result": result}) or 0.0


def test_the_query_vector_cache_counts_hits_and_misses():
    semantic_clause.clear_query_vector_cache()
    provider = _Provider()
    hits, misses = _cache_count("hit"), _cache_count("miss")

    semantic_clause._cached_vector(provider, "budget")  # page 1
    semantic_clause._cached_vector(provider, "budget")  # page 2 of the same query

    assert provider.calls == 1
    assert _cache_count("miss") == misses + 1
    assert _cache_count("hit") == hits + 1


class _ProfiledCluster:
    def __init__(self) -> None:
        self.bodies: list[dict[str, Any]] = []

    def count(self, index=None, body=None):
        return {"count": 1}

    def search(self, index=None, body=None, params=None):
        self.bodies.append(body or {})
        shards = [{"searches": [{"query": [{"time_in_nanos": 1_000_000}]}], "fetch": []}]
        return {
            "took": 3,
            "hits": {"hits": []},
            "aggregations": {"total_files": {"value": 0}},
            **({"profile": {"shards": shards}} if (body or {}).get("profile") else {}),
        }


@pytest.mark.parametrize("neural", [False, True], ids=["keyword", "hybrid"])
def test_the_profile_arm_profiles_the_collapsed_search_and_logs_it(monkeypatch, caplog, neural):
    import time

    client = _ProfiledCluster()
    monkeypatch.setattr(hss, "get_opensearch_client", lambda: client)
    monkeypatch.setattr(hss.HybridSearchService, "_get_neural_model_id", lambda self: "m")
    monkeypatch.setattr(settings, "SEARCH_PROFILE", True)

    with caplog.at_level(logging.INFO, logger=search_profile.logger.name):
        hss.HybridSearchService()._search_with_collapse(
            query="budget",
            search_query="budget",
            filters=[],
            page=1,
            page_size=20,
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

    assert client.bodies[0].get("profile") is True
    assert any("SEARCH PROFILE" in r.getMessage() for r in caplog.records)

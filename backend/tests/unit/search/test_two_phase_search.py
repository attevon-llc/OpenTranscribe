"""Two-phase search: the page keeps scope and sort order; empty or failed phase one falls back."""

from __future__ import annotations

import pytest
from opensearchpy.exceptions import OpenSearchException

from app.services.search import two_phase_search as tp


def _bucket(uuid: str, *, title="t", duration=0.0, size=0, upload="", speakers=()):
    return {
        "key": uuid,
        "title_kw": {"buckets": [{"key": title}]},
        "max_duration": {"value": duration},
        "max_file_size": {"value": size},
        "max_upload_time": {"value_as_string": upload},
        "speakers_kw": {"buckets": [{"key": s} for s in speakers]},
        "min_file_id": {"value": 1},
    }


def test_sort_buckets_orders_by_the_requested_field_and_direction():
    buckets = [_bucket("a", duration=5), _bucket("b", duration=9), _bucket("c", duration=1)]

    assert [b["key"] for b in tp._sort_buckets("duration", "desc", buckets)] == ["b", "a", "c"]
    assert [b["key"] for b in tp._sort_buckets("duration", "asc", buckets)] == ["c", "a", "b"]


def test_filename_sort_is_case_insensitive():
    buckets = [_bucket("a", title="beta"), _bucket("b", title="Alpha"), _bucket("c", title="gamma")]

    assert [b["key"] for b in tp._sort_buckets("filename", "asc", buckets)] == ["b", "a", "c"]


def test_bucket_metadata_defaults_when_aggregations_are_missing():
    meta = tp._bucket_metadata({"key": "x"})

    assert meta["title"] == "" and meta["speakers"] == []
    assert (meta["duration"], meta["file_size"], meta["file_id"]) == (0.0, 0, 0)


def test_a_bucket_without_phase_two_occurrences_yields_no_hit():
    assert tp._build_search_hit_from_bucket(_bucket("a"), None, "q") is None
    assert tp._build_search_hit_from_bucket(_bucket("a"), {"occurrences": []}, "q") is None


def _hit(*args):
    hit = tp._build_search_hit_from_bucket(*args)
    assert hit is not None
    return hit


def _p2(keyword=1, semantic=0, sources=("keyword",)):
    return {
        "occurrences": [object()],
        "title_highlighted": "",
        "match_sources": list(sources),
        "keyword_count": keyword,
        "semantic_count": semantic,
        "best_score": 2.5,
    }


def test_hit_merges_phase_one_metadata_with_phase_two_details():
    hit = _hit(_bucket("a", title="Call", duration=7), _p2(), "zzz")

    assert (hit.file_uuid, hit.title, hit.duration) == ("a", "Call", 7.0)
    assert hit.title_highlighted == "Call"
    assert hit.semantic_only is False and hit.semantic_confidence == ""


def test_a_speaker_named_in_the_query_adds_the_metadata_speaker_source():
    hit = _hit(_bucket("a", speakers=("Ada Lovelace",)), _p2(), "ada lovelace")

    assert "metadata_speaker" in hit.match_sources


def test_the_speaker_source_is_skipped_when_speaker_search_is_off():
    hit = _hit(_bucket("a", speakers=("Ada",)), _p2(), "ada", frozenset({"transcript"}))

    assert "metadata_speaker" not in hit.match_sources


def test_zero_keyword_hits_mean_semantic_only():
    hit = _hit(_bucket("a"), _p2(keyword=0, semantic=2, sources=()), "q")

    assert hit.semantic_only is True and "semantic" in hit.match_sources


class _Client:
    def __init__(self, phase1, fail_phase1=False):
        self.phase1, self.fail_phase1, self.bodies = phase1, fail_phase1, []

    def search(self, index, body, params=None):
        self.bodies.append(body)
        if "hybrid" in body["query"]:
            if self.fail_phase1:
                raise OpenSearchException("boom")
            return {"hits": {"hits": [{"_source": s} for s in self.phase1]}}
        return {"hits": {"hits": []}}


class _Service:
    def __init__(self, client):
        self.client = client
        self.fallback_calls = 0
        self.sorted_empty = 0

    def _client(self):
        return self.client

    def _model_id_for(self, _space):
        return "m"

    def _get_search_fields(self, *_a, **_k):
        return ["f"]

    def _field_options(self, *_a):
        return None

    def _build_text_query(self, q, _f):
        return {"match": {"text": q}}

    def _build_highlight_fields(self, *_a, **_k):
        return {}

    def _sort_buckets(self, by, order, buckets):
        return tp._sort_buckets(by, order, buckets)

    def _phase2_lookup(self, *_a):
        return {}

    def _build_search_hit_from_bucket(self, *_a):
        return None

    def _normalize_relevance_percent(self, _r):
        return None

    def _apply_semantic_highlights(self, *_a):
        return None

    def _search_with_collapse(self, **_k):
        self.fallback_calls += 1
        return "fallback"

    def _sort_and_paginate(self, *_a):
        self.sorted_empty += 1
        return "empty-page"


@pytest.fixture(autouse=True)
def _semantic(monkeypatch):
    monkeypatch.setattr(tp, "semantic_clause", lambda *_a, **_k: {"knn": {}})


def _run(service, page=1, page_size=2, sort_by="duration", sort_order="desc"):
    space = type("S", (), {"read_alias": "alias"})()
    return tp._search_with_two_phase(
        service,
        "hello",
        "hello",
        [{"term": {"owner": 1}}],
        page,
        page_size,
        sort_by,
        sort_order,
        "hybrid",
        {},
        0.0,
        False,
        "pipe",
        space=space,
    )


def _src(uuid, duration):
    return {"file_uuid": uuid, "duration": duration, "title": uuid}


def test_an_empty_first_phase_returns_the_empty_page_without_a_second_query():
    client = _Client([])
    service = _Service(client)

    assert _run(service) == "empty-page"
    assert len(client.bodies) == 1


def test_phase_two_is_scoped_to_the_requested_page_in_sort_order():
    client = _Client([_src("a", 1), _src("b", 9), _src("c", 5), _src("d", 7)])

    response = _run(_Service(client), page=1, page_size=2)
    page_one = client.bodies[1]["query"]["bool"]["filter"][0]["terms"]["file_uuid"]
    client.bodies.clear()
    _run(_Service(client), page=2, page_size=2)
    page_two = client.bodies[1]["query"]["bool"]["filter"][0]["terms"]["file_uuid"]

    assert page_one == ["b", "d"] and page_two == ["c", "a"]
    assert response.total_files == 4 and response.total_pages == 2


def test_the_caller_filters_reach_both_phases():
    client = _Client([_src("a", 1)])

    _run(_Service(client))

    hybrid = client.bodies[0]["query"]["hybrid"]["queries"]
    assert all(q["bool"]["filter"] == [{"term": {"owner": 1}}] for q in hybrid)


def test_a_page_past_the_end_is_empty_and_runs_no_phase_two():
    client = _Client([_src("a", 1)])

    response = _run(_Service(client), page=5)

    assert response.results == [] and response.total_files == 1
    assert len(client.bodies) == 1


def test_a_phase_one_failure_falls_back_to_single_phase_search():
    service = _Service(_Client([], fail_phase1=True))

    assert _run(service) == "fallback"
    assert service.fallback_calls == 1


def test_no_semantic_clause_falls_back_without_querying(monkeypatch):
    monkeypatch.setattr(tp, "semantic_clause", lambda *_a, **_k: None)
    client = _Client([_src("a", 1)])
    service = _Service(client)

    assert _run(service) == "fallback"
    assert client.bodies == []

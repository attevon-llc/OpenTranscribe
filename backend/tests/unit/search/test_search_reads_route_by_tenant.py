"""Every chunk-plane read goes to its tenant's space, embedded by that space's model (#978 SM-B).

Org 1 is on MiniLM in the original index family; org 2 is on mpnet in a named family. The same
query must reach a different alias with a different vector for each, keep the per-user ACL
pre-filter inside the kNN clause, and a space whose served model failed its check must answer
keyword-only without ever being embedded.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from typing import Any

import pytest

from app.services.embeddings import registry
from app.services.search import chunk_retrieval
from app.services.search import hybrid_search_service as hss
from app.services.search import search_infra
from tests.fixtures.space_handles import install_two_tenant_world

pytestmark = pytest.mark.unit


class _Recorder:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def search(self, index=None, body=None, params=None) -> dict[str, Any]:
        self.calls.append({"index": index, "body": body, "params": params or {}})
        return {"hits": {"hits": [], "total": {"value": 0}}}

    def count(self, index=None, body=None) -> dict[str, Any]:
        self.calls.append({"index": index, "body": body, "params": {}})
        return {"count": 1}


@contextmanager
def _no_database():
    yield None


@pytest.fixture
def world(monkeypatch):
    recorder = _Recorder()
    monkeypatch.setattr(hss, "get_opensearch_client", lambda: recorder)
    monkeypatch.setattr(chunk_retrieval, "get_opensearch_client", lambda: recorder)
    monkeypatch.setattr(hss, "_ensure_infrastructure", lambda fusion=None: "pipeline")
    monkeypatch.setattr(search_infra, "ensure_search_pipeline_exists", lambda fusion=None: True)
    # An organization's ACL asks Postgres which collections the caller may read; none here.
    monkeypatch.setattr("app.db.session_utils.session_scope", _no_database)
    monkeypatch.setattr(
        "app.services.media_collections.collection_visibility.org_readable_collection_ids",
        lambda *a, **k: [],
    )
    tenants = install_two_tenant_world(monkeypatch)
    tenants.recorder = recorder
    return tenants


def _vectors(node: Any) -> list[list[float]]:
    found: list[list[float]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "vector":
                found.append(value)
            else:
                found.extend(_vectors(value))
    elif isinstance(node, list):
        for item in node:
            found.extend(_vectors(item))
    return found


def _search(org: int, query: str = "budget") -> None:
    hss.HybridSearchService().search(query, user_id=7, organization_id=org, search_mode="hybrid")


def test_a_search_reads_its_tenants_alias_and_embeds_with_its_tenants_model(world):
    _search(1)
    _search(2)

    semantic = [c for c in world.recorder.calls if _vectors(c["body"])]
    first, second = semantic[0], semantic[-1]
    assert first["index"] == "transcript_search"
    assert second["index"] == f"transcript_search__{world.mpnet_key}"
    assert _vectors(first["body"]) == [[0.1, 0.2, 0.3]]
    assert _vectors(second["body"]) == [[9.0, 9.0]]


def test_no_request_of_a_tenants_search_touches_the_other_tenants_alias(world):
    _search(2)

    assert world.recorder.calls
    assert {c["index"] for c in world.recorder.calls} == {f"transcript_search__{world.mpnet_key}"}


def test_the_acl_prefilter_stays_inside_the_knn_clause_of_a_named_space(world):
    _search(2)

    knn = next(
        json.loads(json.dumps(c["body"])) for c in world.recorder.calls if _vectors(c["body"])
    )
    clauses: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            if "knn" in node:
                clauses.append(node["knn"]["embedding"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(knn)
    assert clauses, "the hybrid body carries no knn clause"
    rendered = json.dumps(clauses[0]["filter"])
    assert "accessible_user_ids" in rendered and '"organization_id": 2' in rendered


def test_a_space_whose_model_failed_its_check_answers_keyword_only(world, monkeypatch):
    monkeypatch.setattr(registry, "mismatched_spaces", lambda: {world.mpnet_key: "not_served"})

    result = hss.HybridSearchService().search(
        "budget", user_id=7, organization_id=2, search_mode="hybrid"
    )
    healthy = world.providers["sentence-transformers/all-MiniLM-L6-v2"]
    broken_calls = len(world.recorder.calls)
    _search(1)

    assert result._fell_back_to_bm25 is True
    assert not any(_vectors(c["body"]) for c in world.recorder.calls[:broken_calls])
    assert world.providers["sentence-transformers/all-mpnet-base-v2"].queries == []
    assert healthy.queries == ["budget"], "the other tenant's semantic search must be unaffected"


def test_the_find_bar_count_reads_the_tenants_alias(world):
    hss.HybridSearchService().count_matches("budget", user_id=7, organization_id=2)

    assert world.recorder.calls[-1]["index"] == f"transcript_search__{world.mpnet_key}"


def test_chat_retrieval_reads_the_tenants_alias_with_the_tenants_vector(world):
    chunk_retrieval.retrieve_chunks("budget", user_id=7, organization_id=2)
    chunk_retrieval.retrieve_digests("budget", user_id=7, organization_id=2)

    assert {c["index"] for c in world.recorder.calls} == {f"transcript_search__{world.mpnet_key}"}
    assert [_vectors(c["body"]) for c in world.recorder.calls] == [[[9.0, 9.0]], [[9.0, 9.0]]]


def test_a_tenant_flip_during_a_search_reruns_it_in_the_new_space(world, monkeypatch):
    from dataclasses import replace

    from app.services.search import space_routing

    seen: list[str] = []
    real = hss.HybridSearchService._search_with_collapse

    def flipping(self, **kwargs):
        seen.append(kwargs["space"].read_alias)
        if len(seen) == 1:
            world.rows[1] = replace(world.rows[2], organization_id=1, generation=1)
        return real(self, **kwargs)

    monkeypatch.setattr(hss.HybridSearchService, "_search_with_collapse", flipping)
    monkeypatch.setattr(space_routing, "resolve_tenant_space", lambda org: world.rows.get(org))

    _search(1)

    assert seen == ["transcript_search", f"transcript_search__{world.mpnet_key}"]

"""The facet request's shape and its scope (#1076 SQ-F).

A facet is an aggregation with no hit list a post-filter could correct, so everything that
keeps another tenant's, a taken-down file's or a hidden file's values out of a count has to be
in the request body. These tests read the body the service sends.
"""

from __future__ import annotations

import json
from contextlib import nullcontext
from typing import Any
from unittest.mock import MagicMock
from unittest.mock import patch

import pytest

from app.services.ingest_artifacts.index_mapping import chunk_plane_clause
from app.services.search import facets
from app.services.search.access_filter import access_filter_clause
from app.services.search.hidden_exclusion import exclude_files_clauses
from app.services.search.tenant_scope import org_filter_clauses

_RESPONSE: dict[str, Any] = {"aggregations": {}}


@pytest.fixture(autouse=True)
def _no_postgres(monkeypatch: pytest.MonkeyPatch) -> None:
    """The organization ACL arm reads the caller's readable collections; give it a fixed set."""
    monkeypatch.setattr(
        "app.services.collection_visibility.org_readable_collection_ids",
        lambda *_a, **_k: [11, 12],
    )
    monkeypatch.setattr("app.db.session_utils.session_scope", lambda: nullcontext(None))


def _sent_body(**kwargs: Any) -> dict[str, Any]:
    client = MagicMock()
    client.search.return_value = _RESPONSE
    with (
        patch.object(facets._client, "opensearch_client", client),
        patch.object(facets, "_chunks_index_verified", return_value=True),
        patch.object(facets, "read_alias", return_value="idx"),
    ):
        facets.get_facets(**kwargs)
    assert client.search.call_args.kwargs["request_cache"] is True
    body: dict[str, Any] = client.search.call_args.kwargs["body"]
    return body


def test_the_scope_that_results_use_is_in_the_hit_query_of_every_facet() -> None:
    body = _sent_body(
        query="budget",
        user_id=7,
        organization_id=3,
        exclude_file_uuids=["hidden-1"],
    )
    scope = body["query"]["bool"]["filter"]
    expected = [
        access_filter_clause(7, 3, include_quarantined=False),
        *org_filter_clauses(3),
        chunk_plane_clause(),
        *exclude_files_clauses(["hidden-1"]),
    ]
    assert [c for c in expected if c not in scope] == []


def test_the_quarantine_exemption_changes_only_the_availability_term() -> None:
    plain = _sent_body(query="", user_id=7)["query"]["bool"]["filter"]
    admin = _sent_body(query="", user_id=7, is_admin=True)["query"]["bool"]["filter"]
    assert access_filter_clause(7, None, include_quarantined=True) in admin
    assert access_filter_clause(7, None, include_quarantined=True) not in plain


def test_no_facet_aggregation_can_widen_the_scope() -> None:
    """Aggregations run inside the hit query: a ``global`` agg would escape its filters."""
    rendered = json.dumps(_sent_body(query="x", user_id=1)["aggs"])
    assert '"global"' not in rendered
    assert "match_all" in rendered  # unselected facets: the hit query is still the cap


def test_each_facet_filter_holds_every_other_selection_and_never_its_own() -> None:
    body = _sent_body(
        query="x",
        user_id=1,
        speakers=["ann"],
        tags=["t1"],
        language="en",
        file_type=["audio"],
        date_from="2026-01-01",
    )
    aggs = body["aggs"]
    own = {
        "speakers": '"speaker": ["ann"]',
        "tags": '"tags": ["t1"]',
        "languages": '"language": "en"',
        "dates": '"upload_time"',
    }
    for name, marker in own.items():
        rendered = json.dumps(aggs[name]["filter"])
        assert marker not in rendered, f"{name} applies its own selection"
        for other, other_marker in own.items():
            if other != name:
                assert other_marker in rendered, f"{name} lost {other}'s selection"
    # The hit query carries no facet selection at all, only scope.
    assert '"ann"' not in json.dumps(body["query"])


def test_every_bucket_counts_files_and_every_agg_is_bounded() -> None:
    body = _sent_body(query="x", user_id=1)
    assert body["size"] == 0
    for name, agg in body["aggs"].items():
        inner = agg["aggs"]["buckets"]
        assert inner["aggs"]["files"]["cardinality"]["field"] == "file_uuid", name
        terms = inner.get("terms")
        if terms:
            assert terms["size"] <= facets.FACET_BUCKET_LIMIT, name
    assert body["aggs"]["dates"]["aggs"]["buckets"]["date_histogram"]["calendar_interval"] == (
        "month"
    )


def test_a_blank_query_counts_every_visible_file() -> None:
    assert _sent_body(query="  ", user_id=1)["query"]["bool"]["must"] == []
    assert _sent_body(query="budget", user_id=1)["query"]["bool"]["must"]


def test_an_unreachable_cluster_is_an_error_not_an_empty_facet() -> None:
    from app.core.exceptions import ServiceUnavailableError

    client = MagicMock()
    client.search.side_effect = RuntimeError("down")
    with (
        patch.object(facets._client, "opensearch_client", client),
        patch.object(facets, "_chunks_index_verified", return_value=True),
        patch.object(facets, "read_alias", return_value="idx"),
        pytest.raises(ServiceUnavailableError),
    ):
        facets.get_facets(query="x", user_id=1)


def test_buckets_are_files_and_filters_agg_buckets_are_unpacked() -> None:
    agg = {
        "buckets": {
            "buckets": {
                "audio": {"doc_count": 9, "files": {"value": 2}},
                "video": {"doc_count": 0, "files": {"value": 0}},
            }
        }
    }
    assert facets._bucket_list(agg) == [{"key": "audio", "count": 2}]

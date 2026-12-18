"""A profile centroid ranking first must not hide a real speaker match (E-4, issue #624).

Profile centroids live in the same index as speaker voiceprints (``document_type: "profile"``).
A centroid is the mean of its members, so it is systematically the nearest document to any
member's embedding. ``find_matching_speaker`` read only ``hits[0]``: the centroid has no
``speaker_id``, so it returned "no match" with real speaker hits behind it, and matching then
stored the voiceprint as a new voice.

The fake index below evaluates the ``must_not exists`` clauses of the query it is sent, so the
test fails on the query the code builds and not on a string it happens to contain.
"""

from __future__ import annotations

from typing import Any

import pytest

USER_ID = 5
QUERY = [1.0, 0.0]


def _os_score(raw_cosine: float) -> float:
    return (1.0 + raw_cosine) / 2.0


def _speaker_doc(speaker_id: int, raw_cosine: float) -> dict[str, Any]:
    return {
        "_score": _os_score(raw_cosine),
        "_source": {"speaker_id": speaker_id, "name": f"speaker-{speaker_id}", "user_id": USER_ID},
    }


def _profile_doc(raw_cosine: float) -> dict[str, Any]:
    return {
        "_score": _os_score(raw_cosine),
        "_source": {"document_type": "profile", "profile_id": 9, "profile_name": "Alice"},
    }


def _excluded_by(filters: list[dict[str, Any]], source: dict[str, Any]) -> bool:
    """True when a ``bool.must_not`` clause of ``filters`` matches ``source``."""
    for clause in filters:
        must_not = clause.get("bool", {}).get("must_not", [])
        for rule in [must_not] if isinstance(must_not, dict) else must_not:
            field = rule.get("exists", {}).get("field")
            if field is not None and field in source:
                return True
    return False


class _FakeIndex:
    """Returns the ranked ``docs`` that survive the query's filters, truncated to its ``k``."""

    def __init__(self, docs: list[dict[str, Any]]) -> None:
        self.docs = docs

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        knn = body["query"]["knn"]["embedding"]
        filters = knn["filter"]["bool"]["filter"]
        kept = [d for d in self.docs if not _excluded_by(filters, d["_source"])]
        return {"hits": {"hits": kept[: knn["k"]]}}


@pytest.fixture
def index(monkeypatch):
    from app.services.opensearch_service import client as os_client
    from app.services.opensearch_service import matching
    from app.services.opensearch_service import speaker_tenancy

    fake = _FakeIndex([])
    monkeypatch.setattr(os_client, "opensearch_client", fake)
    monkeypatch.setattr(speaker_tenancy, "_org_file_ids_of", lambda _user_ids: [])
    monkeypatch.setattr(matching, "ensure_indices_exist", lambda: None)
    monkeypatch.setattr(matching, "get_active_speaker_index", lambda: "speakers_test")
    monkeypatch.setattr(matching, "query_embedding_dimension_mismatch", lambda *_a: False)
    return fake


def _match(**kwargs):
    from app.services.opensearch_service.matching import find_matching_speaker

    return find_matching_speaker(QUERY, USER_ID, **kwargs)


def test_centroid_ranking_first_does_not_hide_the_speaker_behind_it(index):
    index.docs = [_profile_doc(0.97), _speaker_doc(41, 0.93), _speaker_doc(42, 0.60)]

    match = _match()

    assert match is not None, "a centroid ranked first made find_matching_speaker report no match"
    assert match["speaker_id"] == 41
    assert match["confidence"] == pytest.approx(0.93)


def test_the_fake_index_does_return_the_centroid_when_nothing_excludes_it(index):
    """Control: the harness can show the failure, so the test above is not vacuous."""
    index.docs = [_profile_doc(0.97), _speaker_doc(41, 0.93)]

    body = {"query": {"knn": {"embedding": {"k": 5, "filter": {"bool": {"filter": []}}}}}}
    unfiltered = index.search("x", body)

    assert unfiltered["hits"]["hits"][0]["_source"]["document_type"] == "profile"


def test_a_below_threshold_speaker_is_still_no_match(index):
    index.docs = [_profile_doc(0.97), _speaker_doc(41, 0.30)]

    assert _match() is None

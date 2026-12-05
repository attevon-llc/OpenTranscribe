"""Exact highlights for the displayed hybrid page (#1076 SQ-H, arm H2)."""

from typing import Any

from opensearchpy.exceptions import OpenSearchException

from app.services.search.hybrid_highlight import hybrid_text_leg
from app.services.search.hybrid_highlight import hydrate_hybrid_highlights
from app.services.search.search_types import SearchHit
from app.services.search.search_types import SearchOccurrence
from tests.fixtures.space_handles import named_space
from tests.fixtures.space_handles import original_space

TEXT_LEG: dict[str, Any] = {
    "must": [{"match": {"content": "plan"}}],
    "filter": [{"term": {"x": 1}}],
}
HIGHLIGHT: dict[str, Any] = {"fields": {"content": {}}}


class _Client:
    def __init__(self, hits: list[dict[str, Any]] | None = None, error: Exception | None = None):
        self.hits = hits or []
        self.error = error
        self.bodies: list[dict[str, Any]] = []
        self.indices: list[str] = []

    def search(self, index: str, body: dict[str, Any]) -> dict[str, Any]:
        self.bodies.append(body)
        self.indices.append(index)
        if self.error:
            raise self.error
        return {"hits": {"hits": self.hits}}


def _occ(chunk_id: str, *, keyword: bool = True, snippet: str = "synthetic") -> SearchOccurrence:
    return SearchOccurrence(
        snippet=snippet,
        speaker="",
        start_time=0.0,
        end_time=1.0,
        chunk_index=0,
        score=1.0,
        has_keyword_match=keyword,
        chunk_id=chunk_id,
    )


def _hit(*occurrences: SearchOccurrence) -> SearchHit:
    return SearchHit(
        file_uuid="f",
        file_id=1,
        title="t",
        speakers=[],
        tags=[],
        upload_time="",
        language="en",
        occurrences=list(occurrences),
    )


def test_text_leg_is_only_found_on_a_fused_body() -> None:
    fused = {"query": {"hybrid": {"queries": [{"bool": TEXT_LEG}, {"bool": {}}]}}}
    assert hybrid_text_leg(fused) == TEXT_LEG
    assert hybrid_text_leg({"query": {"bool": TEXT_LEG}}) is None


def test_one_ids_request_for_the_keyword_chunks_with_the_text_leg() -> None:
    client = _Client()
    hit = _hit(_occ("a"), _occ("b", keyword=False), _occ("c"))
    hydrate_hybrid_highlights(client, [hit], TEXT_LEG, HIGHLIGHT, "plan", original_space())
    (body,) = client.bodies
    assert body["query"]["bool"]["must"] == TEXT_LEG["must"]
    assert body["query"]["bool"]["filter"] == [*TEXT_LEG["filter"], {"ids": {"values": ["a", "c"]}}]
    assert body["highlight"] == HIGHLIGHT
    assert body["size"] == 2


def test_snippet_is_replaced_sanitised_and_others_are_kept() -> None:
    client = _Client(
        hits=[
            {"_id": "a", "highlight": {"content": ["the <mark>plan</mark> <b>x</b>", "more"]}},
            {"_id": "c", "highlight": {}},
        ]
    )
    a, b, c = _occ("a"), _occ("b", keyword=False, snippet="semantic"), _occ("c")
    hydrate_hybrid_highlights(
        client, [_hit(a, b, c)], TEXT_LEG, HIGHLIGHT, "plan", original_space()
    )
    assert a.snippet == "the <mark>plan</mark> x ... more"
    assert (b.snippet, c.snippet) == ("semantic", "synthetic")


def test_a_failed_request_keeps_the_existing_snippets() -> None:
    client = _Client(error=OpenSearchException("boom"))
    a = _occ("a")
    hydrate_hybrid_highlights(client, [_hit(a)], TEXT_LEG, HIGHLIGHT, "plan", original_space())
    assert a.snippet == "synthetic"


def test_no_request_when_no_chunk_can_be_highlighted() -> None:
    client = _Client()
    hit = _hit(_occ("", keyword=True), _occ("b", keyword=False))
    hydrate_hybrid_highlights(client, [hit], TEXT_LEG, HIGHLIGHT, "x", original_space())
    assert client.bodies == []


def test_the_chunks_are_re_read_through_the_tenants_alias() -> None:
    client = _Client()
    named = named_space("mpnet-768-w128-bbbbbbbb", None)

    hydrate_hybrid_highlights(client, [_hit(_occ("a"))], TEXT_LEG, HIGHLIGHT, "plan", named)

    assert client.indices == ["transcript_search__mpnet-768-w128-bbbbbbbb"]

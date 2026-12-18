"""The in-file "show all" list pages by point in time and closes it at the end (#1076 SQ-P, 9.4).

A fake cluster holds one file's matching chunks; the list must open its PIT on the caller's
tenant alias, page with ``search_after`` (never ``from``), close the PIT on the last page, and
refuse a tampered or expired cursor. The real-engine side is
``tests/integration/test_infile_paging_opensearch.py``.
"""

from __future__ import annotations

from typing import Any

import pytest
from opensearchpy.exceptions import NotFoundError

from app.services.search import infile_paging
from app.services.search.search_cursor import InvalidCursorError

pytestmark = [pytest.mark.unit]

N_MATCHES = 7


class _FakePitCluster:
    def __init__(self) -> None:
        self.opened: list[dict[str, Any]] = []
        self.closed: list[str] = []
        self.bodies: list[dict[str, Any]] = []
        self.expired = False

    def create_pit(self, index=None, params=None):
        self.opened.append({"index": index, "params": params})
        return {"pit_id": f"pit-{len(self.opened)}"}

    def delete_pit(self, body=None):
        self.closed.extend(body["pit_id"])
        return {"pits": [{"successful": True}]}

    def search(self, index=None, body=None, params=None):
        assert index is None, "a PIT search names no index"
        self.bodies.append(body)
        if self.expired:
            raise NotFoundError(404, "search_context_missing_exception", {})
        after = body.get("search_after", [-1.0, -1])
        rows = [
            {
                "_id": f"f_{n}",
                "_source": {
                    "content": f"budget line {n}",
                    "chunk_index": n,
                    "start_time": n * 10.0,
                    "end_time": n * 10.0 + 10,
                    "speaker": "Ann",
                },
                "highlight": {"content.exact": [f"<mark>budget</mark> line {n}"]},
                "sort": [n * 10.0, n],
            }
            for n in range(N_MATCHES)
            if (n * 10.0, n) > (after[0], after[1])
        ]
        return {
            "pit_id": body["pit"]["id"],
            "hits": {"total": {"value": N_MATCHES}, "hits": rows[: body["size"]]},
        }


@pytest.fixture
def cluster(monkeypatch) -> _FakePitCluster:
    fake = _FakePitCluster()
    monkeypatch.setattr(infile_paging, "get_opensearch_client", lambda: fake)
    monkeypatch.setattr(infile_paging, "_redact_snippets", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.services.media_collections.collection_visibility.org_readable_collection_ids",
        lambda *a, **k: [],
    )
    return fake


def _page(cursor: str | None = None, *, limit: int = 3, query: str = "budget"):
    return infile_paging.list_file_occurrences(
        query, user_id=7, file_uuid="file-a", organization_id=None, cursor=cursor, limit=limit
    )


def _walk(limit: int = 3) -> list[infile_paging.OccurrencePage]:
    pages = [_page(limit=limit)]
    while pages[-1].next_cursor:
        pages.append(_page(pages[-1].next_cursor, limit=limit))
    return pages


def test_every_match_is_listed_once_in_time_order(cluster):
    pages = _walk()

    starts = [o.start_time for p in pages for o in p.occurrences]
    assert starts == [n * 10.0 for n in range(N_MATCHES)]
    assert {p.total for p in pages} == {N_MATCHES}


def test_pages_use_search_after_on_one_pit_and_never_an_offset(cluster):
    _walk()

    assert len(cluster.opened) == 1
    assert cluster.opened[0]["params"]["keep_alive"] == infile_paging.PIT_KEEP_ALIVE
    assert all("from" not in b for b in cluster.bodies)
    assert {b["pit"]["id"] for b in cluster.bodies} == {"pit-1"}
    assert "search_after" not in cluster.bodies[0]
    assert all("search_after" in b for b in cluster.bodies[1:])
    assert [b["sort"] for b in cluster.bodies][0] == [
        {"start_time": {"order": "asc"}},
        {"chunk_index": {"order": "asc"}},
    ]


def test_the_pit_is_closed_when_the_list_ends_and_not_before(cluster):
    first = _page()
    assert first.next_cursor is not None
    assert cluster.closed == []

    pages = [first]
    while pages[-1].next_cursor:
        pages.append(_page(pages[-1].next_cursor))

    assert pages[-1].next_cursor is None
    assert cluster.closed == ["pit-1"]


def test_a_list_that_fits_one_page_closes_its_pit_at_once(cluster):
    page = _page(limit=50)

    assert page.next_cursor is None and len(page.occurrences) == N_MATCHES
    assert cluster.closed == ["pit-1"]


def test_the_pit_is_opened_on_the_tenants_read_alias(cluster, monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(
        infile_paging, "resolve", lambda org: SimpleNamespace(read_alias=f"read-for-{org}")
    )
    infile_paging.list_file_occurrences(
        "budget", user_id=7, file_uuid="file-a", organization_id=42, limit=50
    )

    assert cluster.opened[0]["index"] == "read-for-42"


def test_a_tampered_cursor_is_refused_before_opensearch(cluster):
    token = _page().next_cursor
    assert token is not None
    calls = len(cluster.bodies)

    with pytest.raises(InvalidCursorError):
        _page(token[:-2] + ("AA" if not token.endswith("AA") else "BB"))
    assert len(cluster.bodies) == calls


def test_a_cursor_for_another_query_is_refused(cluster):
    token = _page().next_cursor

    with pytest.raises(InvalidCursorError):
        _page(token, query="forecast")


def test_an_expired_pit_says_so(cluster):
    token = _page().next_cursor
    cluster.expired = True

    with pytest.raises(infile_paging.CursorExpiredError):
        _page(token)

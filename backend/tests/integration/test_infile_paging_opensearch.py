"""The in-file "show all" list on a real OpenSearch: every match once, PIT closed (#1076 SQ-P).

Plan sections 7.3 and 9.4. One seeded file holds more matching chunks than two pages; the list
must return every one of them once, in time order, with the same total on every page, read the
other file's matches never, and leave no point in time open once the last page is served. The
unit twin is ``tests/unit/search/test_infile_paging.py``.

Run against a throwaway cluster, never the shared dev one::

    OPENSEARCH_PORT=55691 pytest tests/integration/test_infile_paging_opensearch.py \\
        -m integration -o addopts= -p no:xdist
"""

from __future__ import annotations

import math
import os
import uuid
from typing import Any

import pytest

from tests.fixtures.chunks_plane import point_chunks_plane
from tests.fixtures.opensearch_test_index import create_test_index
from tests.fixtures.opensearch_test_index import delete_test_index

_OPENSEARCH_ABSENT = os.environ.get("SKIP_OPENSEARCH", "True").lower() == "true"

pytestmark = [
    pytest.mark.integration,
    pytest.mark.xdist_group("search_infile_paging"),
    pytest.mark.skipif(
        _OPENSEARCH_ABSENT,
        reason="No OpenSearch reachable (SKIP_OPENSEARCH). Start a throwaway cluster and "
        "export OPENSEARCH_PORT — see the module docstring.",
    ),
]

USER_ID = 1077
FILE = "infile-target"
OTHER = "infile-other"
N_CHUNKS = 160
#: Chunks of FILE that mention the query word: every one but each fifth.
MATCHING = [n for n in range(N_CHUNKS) if n % 5]


def _docs() -> list[tuple[str, dict[str, Any]]]:
    docs = []
    for file_uuid, count in ((FILE, N_CHUNKS), (OTHER, 20)):
        for n in range(count):
            word = "ledger" if (file_uuid == OTHER or n % 5) else "weather"
            text = f"We went over the {word} in part {n} of the call."
            docs.append(
                (
                    f"{file_uuid}_{n}",
                    {
                        "file_id": -1 if file_uuid == FILE else -2,
                        "file_uuid": file_uuid,
                        "user_id": USER_ID,
                        "accessible_user_ids": [USER_ID],
                        "title": file_uuid,
                        "language": "en",
                        "doc_type": "chunk",
                        "chunk_index": n,
                        "content": text,
                        "speaker": "Ann",
                        "start_time": n * 15.0,
                        "end_time": n * 15.0 + 15.0,
                    },
                )
            )
    return docs


@pytest.fixture(scope="module")
def corpus():
    from app.services.opensearch_service import get_opensearch_client
    from app.services.search import index_admin

    client = get_opensearch_client()
    assert client is not None, "SKIP_OPENSEARCH said a cluster was reachable but it is not"
    name = f"test_infile_paging_{uuid.uuid4().hex[:12]}"
    try:
        create_test_index(client, name, index_admin._get_index_body_with_dimension(384))
        actions: list[dict[str, Any]] = []
        for doc_id, doc in _docs():
            actions += [{"index": {"_index": name, "_id": doc_id}}, doc]
        assert not client.bulk(body=actions, refresh=True).get("errors")
        yield client, name
    finally:
        delete_test_index(client, name)


@pytest.fixture
def wired(corpus, monkeypatch):
    from app.services.search import infile_paging

    client, name = corpus
    point_chunks_plane(monkeypatch, name, client=client)
    # Masking is the snippet module's own suite; here the snippets pass through.
    monkeypatch.setattr(infile_paging, "_redact_snippets", lambda *a, **k: None)
    return client


def _page(cursor: str | None = None, limit: int = 50):
    from app.services.search.infile_paging import list_file_occurrences

    return list_file_occurrences(
        "ledger", user_id=USER_ID, file_uuid=FILE, organization_id=None, cursor=cursor, limit=limit
    )


def _open_pits(client) -> set[str]:
    return {p["pit_id"] for p in client.get_all_pits().get("pits", [])}


def test_every_match_once_in_time_order_with_a_stable_total(wired):
    pages = [_page()]
    while pages[-1].next_cursor:
        pages.append(_page(pages[-1].next_cursor))

    chunks = [o.chunk_index for p in pages for o in p.occurrences]
    # 128 matches at 50 a page: exactly three pages, the last one short and cursor-less.
    # (`> 3` was arithmetic for a larger corpus and never held for this one.)
    assert len(pages) == math.ceil(len(MATCHING) / 50) == 3
    assert chunks == MATCHING
    assert {p.total for p in pages} == {len(MATCHING)}
    assert all("<mark>" in o.snippet for p in pages for o in p.occurrences)


def test_no_point_in_time_is_left_open_after_the_last_page(wired):
    before = _open_pits(wired)
    page = _page()
    opened = _open_pits(wired) - before
    assert opened, "the first page of a multi-page list holds a point in time"
    while page.next_cursor:
        page = _page(page.next_cursor)

    assert _open_pits(wired) & opened == set()


def test_a_tampered_cursor_is_refused(wired):
    from app.services.search.search_cursor import InvalidCursorError

    token = _page().next_cursor
    assert token is not None

    with pytest.raises(InvalidCursorError):
        _page(token[::-1])

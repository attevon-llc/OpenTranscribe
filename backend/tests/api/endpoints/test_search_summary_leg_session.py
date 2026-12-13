"""The summary leg reads Postgres through the request's session (RR13 FIX6-APP).

DB-B7 made the filter builder read through ``session_or_own(db)``; a handler that passes no
session makes the collection filter open a second ``SessionLocal``, which cannot see what the
request's own session holds (the harness's savepoint) and returned an empty collection.
"""

from __future__ import annotations

from app.services.search import summary_search as summary_search_mod
from app.services.search.hybrid_search_service import HybridSearchService

SEARCH_PATH = "/api/search"


class _NoResults:
    results: list = []
    total = 0


def test_the_summary_search_gets_the_request_session(
    client, user_token_headers, db_session, monkeypatch
):
    seen: dict[str, object] = {}

    def fake_search_summaries(*_args, **kwargs):
        seen.update(kwargs)
        return _NoResults()

    monkeypatch.setattr(summary_search_mod, "search_summaries", fake_search_summaries)
    monkeypatch.setattr(HybridSearchService, "search", lambda *_a, **_k: None)

    response = client.get(
        SEARCH_PATH,
        params={"q": "roadmap", "result_type": "summaries"},
        headers=user_token_headers,
    )

    assert response.status_code == 200, response.text
    assert seen["db"] is db_session

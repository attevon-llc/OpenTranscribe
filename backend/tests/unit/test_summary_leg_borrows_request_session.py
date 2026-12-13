"""The summary leg lends the request's session to its filter builder (RR13 FIX6-APP).

Without it, ``session_or_own(None)`` opens a second ``SessionLocal`` for the collection
filter's Postgres read, which cannot see rows the request's own session holds (the test
harness's savepoint, or any uncommitted state) and returns an empty collection.
"""

from unittest.mock import MagicMock

from sqlalchemy.orm import Session

from app.api.endpoints import search_helpers
from app.core.redaction_config import EffectiveRedactionConfig
from app.services.request_context import RequestContext
from app.services.search import summary_search


def test_the_summary_payload_passes_the_request_session_to_the_search(monkeypatch):
    seen: dict[str, object] = {}

    def fake_search_summaries(*_args, **kwargs):
        seen.update(kwargs)
        return summary_search.SummarySearchResult(results=[], total=0)

    monkeypatch.setattr(summary_search, "search_summaries", fake_search_summaries)
    request_session = MagicMock(spec=Session)
    ctx = MagicMock(spec=RequestContext)
    ctx.user = MagicMock(id=1)
    ctx.org_id = None
    ctx.bypass = MagicMock(sees_all_in_scope=False)

    payload = search_helpers._summary_search_payload(
        MagicMock(spec=EffectiveRedactionConfig),
        ctx,
        "roadmap",
        1,
        20,
        request_session,
        collection_id=7,
    )

    assert seen["db"] is request_session
    assert seen["collection_id"] == 7
    assert payload == {"summary_results": [], "summary_total": 0}

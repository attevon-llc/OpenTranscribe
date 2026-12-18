"""Functional tests for ``GET /api/search/count`` and ``GET /api/search/suggestions``.

Both were listed by ``scripts/guards/audit-route-coverage.py`` as referenced by no test.
They are the two "as you type" reads: the in-page find bar polls ``/count`` on every
keystroke to learn whether matches exist past the segments the browser has loaded,
and the search box polls ``/suggestions`` for autocomplete.

Split out of ``test_search_admin_routes.py`` deliberately: these are
``get_current_active_user`` reads with no side effect, while everything in that file
is an admin verb that starts or stops deployment-wide work. Mixing them would put a
reindex dispatch and a keystroke poll under one module docstring.

The scoping tests substitute the search engine, because "which filters went to
OpenSearch" is not observable from a response body — and the filter that scopes a
count to the caller is the one that must never be dropped.

⚠️ ``count_matches`` degrades to ``0`` only when there is no OpenSearch CLIENT at all
(``get_opensearch_client()`` returns ``None``) — it no longer degrades to ``0`` when a
client exists but the query itself fails, e.g. a client pointed at a cluster that isn't
actually reachable. Issue #817 made that a hard ``503`` on purpose: an unmatchable-looking
``0`` and "the count could not be trusted" must stay distinguishable, or a quarantine
exclusion that silently failed to apply would look identical to a genuinely empty result.
Constructing an ``OpenSearch(...)`` client never checks reachability, so CI (no live
cluster, no ``SKIP_OPENSEARCH`` gate on this module) hits exactly that path — a real client
whose ``.search()`` raises. Tests that need a working query, including "an unmatchable
query returns 0", substitute the engine like ``test_count_returns_the_engines_total``
does; only genuinely client-independent behaviour (``get_suggestions`` degrading to ``[]``)
may still assert against whatever cluster happens to be configured.
"""

from __future__ import annotations

import uuid as uuid_pkg
from unittest.mock import patch

from fastapi import status

from tests.fixtures.opensearch_filter_eval import matches_all

COUNT = "/api/search/count"
SUGGESTIONS = "/api/search/suggestions"


class _StandInEngine:
    """Records the search bodies it is given and answers with a canned total."""

    def __init__(self, total: int = 0, hits: list | None = None) -> None:
        self.total = total
        self.hits = hits or []
        self.bodies: list[dict] = []

    def search(self, *, index: str, body: dict) -> dict:  # index unused
        self.bodies.append(body)
        return {"hits": {"total": {"value": self.total}, "hits": self.hits}}


def _standin_count_engine(engine: _StandInEngine):
    """Substitute the engine for ``count_matches`` only, index checks included."""
    return (
        patch(
            "app.services.search.hybrid_search_service.get_opensearch_client",
            return_value=engine,
        ),
        patch("app.services.search.hybrid_search_service._ensure_infrastructure", lambda: None),
    )


# ---------------------------------------------------------------------------
# GET /count
# ---------------------------------------------------------------------------
def test_count_of_an_unmatchable_query_is_zero(client, user_token_headers):
    """The shape the find bar reads, when OpenSearch answers with no hits.

    A random token cannot appear in any transcript, so ``0`` is the answer — but the
    response must still be the ``{"total": int}`` envelope. The find bar does
    ``body.total > loaded`` with no guard, so a bare integer or a renamed key breaks
    it silently. Engine substituted (module docstring): #817 made a genuinely
    unreachable cluster a 503, not a 0, so this needs a working query to test the
    zero-hits case rather than the no-client one.
    """
    engine = _StandInEngine(total=0)
    index_patch, infra_patch = _standin_count_engine(engine)

    with index_patch, infra_patch:
        response = client.get(COUNT, headers=user_token_headers, params={"q": uuid_pkg.uuid4().hex})

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["total"] == 0


def test_count_returns_the_parsed_query_the_find_bar_matches_by(client, user_token_headers):
    """The count carries the one parser's reading of ``q`` (phrase, exclusion, prefix, OR).

    The in-file find bar applies this view to loaded text instead of parsing the query itself
    (#1076 SQ-H). Engine substituted.
    """
    engine = _StandInEngine(total=4)
    index_patch, infra_patch = _standin_count_engine(engine)

    with index_patch, infra_patch:
        response = client.get(
            COUNT,
            headers=user_token_headers,
            params={"q": '"next quarter" OR plan* -budget speaker:Ana'},
        )

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["query"] == {
        "include": [
            {"text": "next quarter", "phrase": True, "prefix": False},
            {"text": "plan", "phrase": False, "prefix": True},
        ],
        "exclude": [{"text": "budget", "phrase": False, "prefix": False}],
    }


def test_count_returns_the_engines_total(client, user_token_headers):
    """The handler reports the engine's count rather than the page size.

    Catches the handler counting returned hits instead of reading
    ``track_total_hits`` — the find bar would then cap at the page size and stop
    reporting "more matches below" on long transcripts. Engine substituted.
    """
    engine = _StandInEngine(total=137)
    index_patch, infra_patch = _standin_count_engine(engine)

    with index_patch, infra_patch:
        response = client.get(COUNT, headers=user_token_headers, params={"q": "pricing"})

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["total"] == 137
    assert engine.bodies[0]["size"] == 0
    assert engine.bodies[0]["track_total_hits"] is True


def test_count_is_scoped_to_the_caller_and_optionally_one_file(
    client, db_session, user_token_headers, normal_user
):
    """Every count carries the caller's own id, and ``file_uuid`` narrows to one file.

    This is the isolation invariant: without the ``accessible_user_ids`` filter the
    find bar would report matches from other accounts' transcripts. Not observable
    from the response, hence the substituted engine.

    ``file_uuid`` must name a REAL file the caller can see (issue #817): the
    endpoint now resolves it through the permission chokepoint before ever
    reaching OpenSearch, so a made-up uuid 404s rather than reaching the engine
    at all — see ``test_search_count_quarantine.py`` for that behaviour.
    """
    from tests.fixtures.user_owned_rows import make_media_file

    engine = _StandInEngine(total=1)
    index_patch, infra_patch = _standin_count_engine(engine)
    owned = make_media_file(db_session, int(normal_user.id))
    file_uuid = str(owned.uuid)

    with index_patch, infra_patch:
        client.get(COUNT, headers=user_token_headers, params={"q": "pricing"})
        client.get(
            COUNT, headers=user_token_headers, params={"q": "pricing", "file_uuid": file_uuid}
        )

    unscoped, scoped = (b["query"]["bool"]["filter"] for b in engine.bodies)
    # Evaluated, not pinned: the ACL term sits inside the clause that also drops trashed and
    # taken-down files (``access_filter_clause``).
    mine = {"accessible_user_ids": [normal_user.id], "doc_type": "chunk"}
    theirs = {"accessible_user_ids": [normal_user.id + 1], "doc_type": "chunk"}
    assert matches_all(mine, unscoped) and not matches_all(theirs, unscoped)
    assert {"term": {"file_uuid": file_uuid}} not in unscoped
    assert {"term": {"file_uuid": file_uuid}} in scoped


def test_count_rejects_a_missing_query(client, user_token_headers):
    response = client.get(COUNT, headers=user_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_count_rejects_an_empty_query(client, user_token_headers):
    """``min_length=1``: an empty find bar must not issue a corpus-wide match_all."""
    response = client.get(COUNT, headers=user_token_headers, params={"q": ""})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_count_requires_authentication(client):
    response = client.get(COUNT, params={"q": "pricing"})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


# ---------------------------------------------------------------------------
# GET /suggestions
# ---------------------------------------------------------------------------
def test_suggestions_for_an_unmatchable_prefix_is_an_empty_list(client, user_token_headers):
    """A JSON array is the contract; the SPA maps over it without a null check."""
    response = client.get(
        SUGGESTIONS, headers=user_token_headers, params={"q": uuid_pkg.uuid4().hex}
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == []


def test_suggestions_rejects_a_one_character_prefix(client, user_token_headers):
    """``min_length=2`` — one character would match most of the corpus."""
    response = client.get(SUGGESTIONS, headers=user_token_headers, params={"q": "a"})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_suggestions_rejects_a_limit_above_the_ceiling(client, user_token_headers):
    """``le=20``: the dropdown is bounded server-side, not by the caller."""
    response = client.get(SUGGESTIONS, headers=user_token_headers, params={"q": "pri", "limit": 21})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_suggestions_rejects_a_zero_limit(client, user_token_headers):
    response = client.get(SUGGESTIONS, headers=user_token_headers, params={"q": "pri", "limit": 0})
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


# The quarantine exclusion for suggestions used to be a DB post-filter here,
# covering titles only (and unable to reach the speaker leg at all, since a
# speaker suggestion carries no file linkage to post-filter against). It has
# moved INTO ``HybridSearchService.get_suggestions`` itself (issue #817), so
# mocking that method — as the two tests this comment replaced did — would
# bypass the very logic under test. See ``test_search_suggestions_quarantine.py``
# for the exclusion's coverage, at the OpenSearch-body level.


def test_suggestions_requires_authentication(client):
    response = client.get(SUGGESTIONS, params={"q": "pri"})
    assert response.status_code == status.HTTP_401_UNAUTHORIZED


def test_suggestions_engine_is_asked_for_the_callers_own_scope(
    client, user_token_headers, normal_user
):
    """The prefix, limit and caller identity are all passed through, unmodified.

    A dropped ``user_id`` would offer one account's titles to another; a dropped
    ``limit`` would let the dropdown grow unbounded. Recorded through a real
    stand-in rather than a mock assertion.
    """
    calls: list[dict] = []

    def _record(
        _self, *, prefix, user_id, limit, organization_id, is_admin, exclude_file_uuids, db
    ):
        calls.append(
            {
                "prefix": prefix,
                "user_id": user_id,
                "limit": limit,
                "organization_id": organization_id,
                "is_admin": is_admin,
            }
        )
        return []

    with patch(
        "app.services.search.hybrid_search_service.HybridSearchService.get_suggestions", _record
    ):
        response = client.get(
            SUGGESTIONS, headers=user_token_headers, params={"q": "pric", "limit": 5}
        )

    assert response.status_code == status.HTTP_200_OK
    assert calls == [
        {
            "prefix": "pric",
            "user_id": normal_user.id,
            "limit": 5,
            "organization_id": None,
            "is_admin": False,
        }
    ]

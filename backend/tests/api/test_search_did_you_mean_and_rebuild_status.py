"""Two search reads over HTTP: ``GET /api/search/did-you-mean`` and ``GET /api/search/rebuild``.

The suggester's tenant safety is proven against a real cluster elsewhere
(``tests/unit/search/test_did_you_mean_tenant_safe.py``); pinned here is each route's contract:
the query bounds and the caller scope handed to the suggester, and the admin-only rebuild status.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

from app.core.constants.search import SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS


def test_did_you_mean_returns_the_suggestion_scoped_to_the_caller(
    client, user_token_headers, normal_user
):
    suggestion = {"text": "meeting", "highlighted": "<em>meeting</em>"}
    with patch(
        "app.services.search.did_you_mean.get_did_you_mean", return_value=suggestion
    ) as suggest:
        response = client.get("/api/search/did-you-mean?q=meetng", headers=user_token_headers)

    assert response.status_code == 200, response.text
    assert response.json() == {"suggestion": suggestion}
    args, kwargs = suggest.call_args
    assert args == ("meetng", normal_user.id)
    assert kwargs["include_quarantined"] is False, "an ordinary caller never sees held files"


def test_did_you_mean_answers_null_when_there_is_no_better_term(client, user_token_headers):
    with patch("app.services.search.did_you_mean.get_did_you_mean", return_value=None):
        response = client.get("/api/search/did-you-mean?q=zzzzzz", headers=user_token_headers)

    assert response.json() == {"suggestion": None}


def test_did_you_mean_bounds_the_query(client, user_token_headers):
    with patch("app.services.search.did_you_mean.get_did_you_mean") as suggest:
        too_short = client.get("/api/search/did-you-mean?q=ab", headers=user_token_headers)
        too_long = client.get(
            f"/api/search/did-you-mean?q={'a' * (SEARCH_DIDYOUMEAN_MAX_QUERY_CHARS + 1)}",
            headers=user_token_headers,
        )

    assert (too_short.status_code, too_long.status_code) == (422, 422)
    suggest.assert_not_called()


def test_did_you_mean_needs_a_login(client):
    assert client.get("/api/search/did-you-mean?q=meeting").status_code == 401


def test_rebuild_status_reports_the_topology_and_no_active_run(client, admin_token_headers):
    topology = SimpleNamespace(
        legacy=False,
        live_index="transcript_chunks_v6_0001",
        write_index="transcript_chunks_v6_0001",
        retained_indices=("transcript_chunks_v6_0000",),
    )
    with (
        patch("app.api.endpoints.search.search_rebuild.topology.describe", return_value=topology),
        patch("app.api.endpoints.search.search_rebuild.topology.live_spec", return_value=None),
        patch("app.services.search.index_health.backfill_pending", return_value=True),
    ):
        response = client.get("/api/search/rebuild", headers=admin_token_headers)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["live_index"] == "transcript_chunks_v6_0001"
    assert body["retained_indices"] == ["transcript_chunks_v6_0000"]
    assert body["live_spec"] is None
    assert body["backfill_pending"] is True
    assert body["run"] is None


def test_rebuild_status_is_a_503_when_the_cluster_cannot_answer(client, admin_token_headers):
    from opensearchpy.exceptions import ConnectionError as OpenSearchConnectionError

    with patch(
        "app.api.endpoints.search.search_rebuild.topology.describe",
        side_effect=OpenSearchConnectionError("N/A", "down", Exception("down")),
    ):
        response = client.get("/api/search/rebuild", headers=admin_token_headers)

    assert response.status_code == 503


def test_rebuild_status_is_for_admins_only(client, user_token_headers):
    assert client.get("/api/search/rebuild", headers=user_token_headers).status_code == 403

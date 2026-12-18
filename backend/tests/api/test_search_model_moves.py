"""Tenant moves over HTTP: who may start one, what a refusal looks like, what the page shows (#978 SM-C).

The move itself is unit-tested over in-memory stand-ins (``tests/unit/test_tenant_move_*``); here
the boundaries of the two routers are driven through the real app: the capability that hides the
organization routes, the org-admin gate, the typed 409 with one fixed sentence per reason, the
cursor-paged run history (public ids only), and the platform routes' deployment-scope gate.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import status

from app.core.capabilities import COMMUNITY_CAPABILITIES
from app.core.capabilities import reset_capability_resolver
from app.core.capabilities import set_capability_resolver
from app.services.search import space_admin
from app.services.search import space_queries
from tests.fixtures.state_resets import reset_resolvers

ORG_ROUTE = "/api/org-admin/search-model"
PLATFORM_RUNS = "/api/search/space-runs"
MODEL = "huggingface/sentence-transformers/all-mpnet-base-v2"


def _capabilities(**overrides: bool) -> None:
    caps = {
        **COMMUNITY_CAPABILITIES,
        "organizations": True,
        "search.model_choice": True,
        **overrides,
    }
    set_capability_resolver(lambda _request: caps)


@pytest.fixture(autouse=True)
def _on():
    _capabilities()
    reset_resolvers()
    yield
    reset_capability_resolver()
    reset_resolvers()


@pytest.fixture
def personal_row(db_session):
    """The migration seeds the personal row; make sure one exists so an organization inherits it."""
    if space_queries.tenant_space(db_session, None) is None:
        space = space_queries.insert_space(
            db_session, space_key=f"s-{uuid.uuid4().hex[:8]}", spec={"model": "m"}, state="live"
        )
        from app.models.search_embedding_space import SearchTenantSpace

        db_session.add(SearchTenantSpace(organization_id=None, space_id=space.id))
        db_session.flush()


def test_every_organization_route_is_a_404_while_the_capability_is_off(client, gov):
    _capabilities(**{"search.model_choice": False})
    with gov.acting_as(gov.admin):
        assert client.get(ORG_ROUTE).status_code == status.HTTP_404_NOT_FOUND
        assert client.put(ORG_ROUTE, json={"model_name": MODEL}).status_code == 404
        assert client.post(f"{ORG_ROUTE}/rollback").status_code == 404
        assert client.post(f"{ORG_ROUTE}/cancel").status_code == 404


def test_a_member_who_is_not_an_administrator_is_refused(client, gov):
    with gov.acting_as(gov.alice):
        assert client.get(ORG_ROUTE).status_code == status.HTTP_403_FORBIDDEN
        assert client.put(ORG_ROUTE, json={"model_name": MODEL}).status_code == 403


def test_the_administrator_sees_the_organizations_space_without_an_integer_key(
    client, gov, personal_row
):
    with gov.acting_as(gov.admin):
        response = client.get(ORG_ROUTE)

    assert response.status_code == status.HTTP_200_OK
    body = response.json()
    assert set(body) == {"current_space", "allowed_models", "open_run", "recent_runs"}
    assert uuid.UUID(body["current_space"]["uuid"])
    assert "id" not in body["current_space"]
    assert body["open_run"] is None and body["recent_runs"] == []


def test_a_refused_move_is_a_409_with_a_reason_and_one_fixed_sentence(
    client, gov, personal_row, monkeypatch
):
    # Per-tenant models need the remote provider; the engine makes that the default, so the
    # refusal is only reachable when a deployment explicitly runs the OpenSearch provider.
    monkeypatch.setattr(space_admin.settings, "SEARCH_EMBEDDING_PROVIDER", "opensearch")
    with gov.acting_as(gov.admin):
        response = client.put(ORG_ROUTE, json={"model_name": MODEL})

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {
        "reason": "provider_not_remote",
        "message": space_admin.REFUSAL_TEXT["provider_not_remote"],
    }


def test_on_the_default_remote_provider_a_model_off_the_allow_list_is_refused(
    client, gov, personal_row, monkeypatch
):
    monkeypatch.setattr(space_admin.settings, "SEARCH_EMBEDDING_PROVIDER", "remote")
    with gov.acting_as(gov.admin):
        response = client.put(ORG_ROUTE, json={"model_name": MODEL})

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {
        "reason": "not_allowed",
        "message": space_admin.REFUSAL_TEXT["not_allowed"],
    }


def test_a_body_with_an_unknown_field_or_an_empty_model_is_a_422(client, gov):
    with gov.acting_as(gov.admin):
        assert client.put(ORG_ROUTE, json={"model_name": ""}).status_code == 422
        extra = client.put(ORG_ROUTE, json={"model_name": MODEL, "organization_id": 5})
        assert extra.status_code == 422


def test_cancel_and_rollback_without_an_open_move_say_so(client, gov, personal_row):
    with gov.acting_as(gov.admin):
        for action in ("cancel", "rollback"):
            response = client.post(f"{ORG_ROUTE}/{action}")
            assert response.status_code == status.HTTP_409_CONFLICT, action
            assert response.json()["detail"]["reason"] == "not_a_move"


def test_the_platform_history_is_a_cursor_page_of_public_ids(support_world):
    from app.services.search import rebuild_run_queries as runs

    w = support_world
    for _ in range(3):
        runs.insert_run(
            w.db,
            uuid=uuid.uuid4(),
            kind="rebuild",
            state="retired",
            source_index="a",
            target_index="b",
            model_name="m",
            previous_model_name="p",
            spec={"model": "m"},
        )
    w.db.commit()

    first = w.client.get(PLATFORM_RUNS, headers=w.super_headers, params={"limit": 2})
    assert first.status_code == status.HTTP_200_OK, first.text
    page = first.json()
    assert len(page["runs"]) == 2 and page["next_cursor"] is not None
    assert all("id" not in run for run in page["runs"])
    second = w.client.get(
        PLATFORM_RUNS, headers=w.super_headers, params={"limit": 2, "cursor": page["next_cursor"]}
    )
    assert second.status_code == status.HTTP_200_OK, second.text
    assert {r["uuid"] for r in page["runs"]}.isdisjoint({r["uuid"] for r in second.json()["runs"]})


def test_a_run_that_is_not_a_move_is_refused_not_a_500(support_world):
    w = support_world
    for action in ("cancel", "rollback"):
        response = w.client.post(
            f"{PLATFORM_RUNS}/{uuid.uuid4()}/{action}", headers=w.super_headers
        )
        assert response.status_code == status.HTTP_409_CONFLICT, (action, response.text)
        assert response.json()["detail"]["reason"] == "not_a_move"


def test_the_platform_routes_refuse_an_ordinary_member(support_world):
    w = support_world
    assert w.client.get(PLATFORM_RUNS, headers=w.owner_headers).status_code == 403
    put = w.client.put(
        "/api/search/personal-model", headers=w.owner_headers, json={"model_name": MODEL}
    )
    assert put.status_code == status.HTTP_403_FORBIDDEN

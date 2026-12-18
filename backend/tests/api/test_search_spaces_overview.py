"""The embedding-space admin screens' reads and the allow-list write over HTTP (#978 SM-E).

The platform overview (served models, spaces, allow-list), the organization's language mix, and
the gates around them: platform admins only, public ids only, the deployment-scope refusal, the
capability that hides the organization routes.
"""

from __future__ import annotations

import uuid

import pytest
from fastapi import status

from app.core.capabilities import COMMUNITY_CAPABILITIES
from app.core.capabilities import reset_capability_resolver
from app.core.capabilities import set_capability_resolver
from app.services.embeddings import registry
from app.services.embeddings.space import SpaceIdentity
from app.services.search import space_admin
from app.services.search import space_queries
from tests.fixtures.state_resets import reset_resolvers

SPACES = "/api/search/spaces"
ALLOW = "/api/search/allowed-models"
MIX = "/api/org-admin/search-model/language-mix"
MODEL = "huggingface/sentence-transformers/all-MiniLM-L6-v2"


def _identity(model: str = "sentence-transformers/all-MiniLM-L6-v2") -> SpaceIdentity:
    return SpaceIdentity(model, None, 384, 256, "cosinesimil", None, "fp32")


@pytest.fixture(autouse=True)
def _caps():
    caps = {**COMMUNITY_CAPABILITIES, "organizations": True, "search.model_choice": True}
    set_capability_resolver(lambda _request: caps)
    reset_resolvers()
    yield
    reset_capability_resolver()
    reset_resolvers()


@pytest.fixture
def personal_row(db_session):
    """The migration seeds the personal row; make sure one exists."""
    if space_queries.tenant_space(db_session, None) is None:
        space = space_queries.insert_space(
            db_session, space_key=f"s-{uuid.uuid4().hex[:8]}", spec={"model": "m"}, state="live"
        )
        from app.models.search_embedding_space import SearchTenantSpace

        db_session.add(SearchTenantSpace(organization_id=None, space_id=space.id))
        db_session.flush()


@pytest.fixture
def served(monkeypatch):
    """One served model with two replicas; the cluster is never asked."""
    entry = registry.ServedSpace(_identity(), ("http://tei-a", "http://tei-b"))
    monkeypatch.setattr(space_admin, "served_registry", lambda: registry.ServedRegistry([entry]))
    return entry


def test_the_overview_names_each_slot_with_its_replicas_and_tenants(
    support_world, served, personal_row
):
    w = support_world
    space = space_queries.insert_space(
        w.db,
        space_key=f"s-{uuid.uuid4().hex[:8]}",
        spec={
            "model": served.space_identity.model,
            "revision": None,
            "dimension": 384,
            "window_tokens": 256,
            "space_type": "cosinesimil",
        },
        state="live",
    )
    w.db.commit()

    response = w.client.get(SPACES, headers=w.super_headers)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    (slot,) = body["slots"]
    assert (slot["model"], slot["replicas"], slot["dimension"]) == (
        served.space_identity.model,
        2,
        384,
    )
    assert (
        slot["catalog_name"] == MODEL and slot["fingerprint"] == served.space_identity.fingerprint()
    )
    assert space.space_key in slot["space_keys"]
    row = next(s for s in body["spaces"] if s["space"]["uuid"] == str(space.uuid))
    assert row["health"] == "ok" and row["tenants"] == 0
    assert "id" not in row["space"] and MODEL in body["catalog_models"]
    assert uuid.UUID(body["personal_space_uuid"])


def test_a_space_whose_model_is_not_served_reads_not_served(support_world, served):
    w = support_world
    space_queries.insert_space(
        w.db,
        space_key=f"s-{uuid.uuid4().hex[:8]}",
        spec={
            "model": "someone/else",
            "dimension": 8,
            "window_tokens": 256,
            "space_type": "cosinesimil",
        },
        state="live",
    )
    w.db.commit()

    body = w.client.get(SPACES, headers=w.super_headers).json()

    assert {s["health"] for s in body["spaces"] if s["space"]["model"] == "someone/else"} == {
        "not_served"
    }


def test_only_a_platform_admin_reads_the_overview_or_sets_the_allow_list(support_world):
    w = support_world
    assert w.client.get(SPACES, headers=w.owner_headers).status_code == status.HTTP_403_FORBIDDEN
    put = w.client.put(ALLOW, headers=w.owner_headers, json={"models": [MODEL]})
    assert put.status_code == status.HTTP_403_FORBIDDEN


def test_the_allow_list_is_stored_deduplicated_and_shown_back(support_world, served):
    w = support_world
    put = w.client.put(ALLOW, headers=w.super_headers, json={"models": [MODEL, MODEL]})

    assert put.status_code == status.HTTP_200_OK, put.text
    assert put.json() == [MODEL]
    assert w.client.get(SPACES, headers=w.super_headers).json()["allowed_models"] == [MODEL]


def test_an_unknown_model_on_the_allow_list_is_a_409_and_nothing_is_stored(support_world, served):
    w = support_world
    before = w.client.get(SPACES, headers=w.super_headers).json()["allowed_models"]

    put = w.client.put(ALLOW, headers=w.super_headers, json={"models": [MODEL, "not/a-model"]})

    assert put.status_code == status.HTTP_409_CONFLICT
    assert put.json()["detail"]["reason"] == "unknown_model"
    assert w.client.get(SPACES, headers=w.super_headers).json()["allowed_models"] == before


def test_an_allow_list_with_an_unknown_field_is_a_422(support_world):
    w = support_world
    put = w.client.put(ALLOW, headers=w.super_headers, json={"models": [], "organization": 1})
    assert put.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_the_language_mix_carries_committed_numbers_and_no_integer_keys(client, gov):
    with gov.acting_as(gov.admin):
        response = client.get(MIX)

    assert response.status_code == status.HTTP_200_OK, response.text
    body = response.json()
    assert body["english_baseline"]["metric"] == "nDCG@10"
    assert body["multilingual_baseline"]["value"] > body["english_baseline"]["value"]
    assert set(body) >= {"total_files", "non_english_percent", "suggest_multilingual", "languages"}


def test_the_language_mix_is_a_404_while_the_capability_is_off_and_a_403_for_a_member(client, gov):
    with gov.acting_as(gov.alice):
        assert client.get(MIX).status_code == status.HTTP_403_FORBIDDEN
    caps = {**COMMUNITY_CAPABILITIES, "organizations": True, "search.model_choice": False}
    set_capability_resolver(lambda _request: caps)
    with gov.acting_as(gov.admin):
        assert client.get(MIX).status_code == status.HTTP_404_NOT_FOUND

"""A custom vocabulary request body is validated by its schema, not read by hand (audit D4).

``bool("false")`` stored ``True`` on update and a non-boolean ``is_active`` reached the database
on create. The routes now take the Pydantic schemas, so a bad value is a 422 before any work.
The route table is mounted on a bare app with the session and the context stubbed: nothing here
needs a database.
"""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.deps_context import get_current_context
from app.api.endpoints.asr import custom_vocabulary
from app.db.base import get_db
from app.models.user import User
from app.services.access.request_context import RequestContext

pytestmark = pytest.mark.unit


@pytest.fixture
def row() -> SimpleNamespace:
    return SimpleNamespace(
        id=5,
        uuid=uuid4(),
        user_id=1,
        organization_id=None,
        term="before",
        domain="general",
        category=None,
        is_active=True,
        created_at=None,
        updated_at=None,
    )


@pytest.fixture
def client(monkeypatch, row) -> TestClient:
    monkeypatch.setattr(custom_vocabulary, "find_own_term", lambda *a, **k: None)
    monkeypatch.setattr(custom_vocabulary, "own_term_clashes", lambda *a, **k: False)
    monkeypatch.setattr(custom_vocabulary, "own_term_pairs", lambda *a, **k: set())
    monkeypatch.setattr(custom_vocabulary, "_get_term_in_tenant", lambda *a, **k: row)
    app = FastAPI()
    app.include_router(custom_vocabulary.router, prefix="/vocab")
    app.dependency_overrides[get_db] = lambda: MagicMock()
    app.dependency_overrides[get_current_context] = lambda: RequestContext(
        user=User(id=1), org_id=None
    )
    return TestClient(app)


@pytest.mark.parametrize("value", ["maybe", [], {"x": 1}, None])
def test_create_rejects_a_non_boolean_is_active(client, value):
    resp = client.post("/vocab", json={"term": "ELISA", "is_active": value})

    assert resp.status_code == 422


@pytest.mark.parametrize("value", ["maybe", [], {"x": 1}, None])
def test_update_rejects_a_non_boolean_is_active(client, row, value):
    resp = client.put(f"/vocab/{row.uuid}", json={"is_active": value})

    assert resp.status_code == 422
    assert row.is_active is True


@pytest.mark.parametrize(("sent", "stored"), [("false", False), (False, False), ("true", True)])
def test_update_parses_a_boolean_instead_of_truthiness(client, row, sent, stored):
    row.is_active = not stored

    resp = client.put(f"/vocab/{row.uuid}", json={"is_active": sent})

    assert resp.status_code == 200
    assert row.is_active is stored


def test_update_changes_only_the_fields_sent(client, row):
    resp = client.put(f"/vocab/{row.uuid}", json={"category": "lab"})

    assert resp.status_code == 200
    assert (row.term, row.domain, row.category, row.is_active) == ("before", "general", "lab", True)


def test_update_still_rejects_an_unknown_domain_and_an_empty_term(client, row):
    assert client.put(f"/vocab/{row.uuid}", json={"domain": "bogus"}).status_code == 422
    assert client.put(f"/vocab/{row.uuid}", json={"term": "  "}).status_code == 422


def test_bulk_import_reports_a_non_boolean_is_active_as_a_skipped_item(client):
    resp = client.post(
        "/vocab/bulk",
        json={"terms": [{"term": "a", "is_active": "maybe"}, {"term": "b", "is_active": "false"}]},
    )

    assert resp.status_code == 201
    data = resp.json()
    assert data["skipped"] == 1
    assert data["created"] == 1
    assert len(data["errors"]) == 1

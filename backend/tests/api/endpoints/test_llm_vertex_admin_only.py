"""Vertex signs in as the SERVER's Google identity, so only an admin may configure or test it.

A user shared an admin's Vertex connection may still USE it; creating, editing, switching an
existing connection to it, and testing it are admin-only. Driven by
``ProviderSpec.requires_admin`` (registry), not a provider branch.
"""

from __future__ import annotations

from app.api.endpoints.llm.llm_config_helpers import ADMIN_ONLY_PROVIDER_CODE
from app.api.endpoints.llm.llm_config_helpers import ADMIN_ONLY_PROVIDER_MESSAGE

_BASE = "/api/llm-settings"
_VERTEX = {
    "name": "vertex-one",
    "provider": "vertex",
    "model_name": "google/gemini-2.5-flash",
    "provider_options": {"project_id": "some-project", "region": "us-central1"},
}
_OPENAI = {
    "name": "plain",
    "provider": "openai",
    "model_name": "gpt-4o",
    "api_key": "sk-test-key",
}


def _assert_refused(resp):
    assert resp.json()["detail"] == {
        "code": ADMIN_ONLY_PROVIDER_CODE,
        "message": ADMIN_ONLY_PROVIDER_MESSAGE,
    }
    assert "some-project" not in resp.text


def test_catalog_flags_vertex_admin_only(client):
    rows = {p["provider"]: p for p in client.get(f"{_BASE}/providers").json()["providers"]}
    assert rows["vertex"]["requires_admin"] is True
    assert rows["openai"]["requires_admin"] is False


def test_non_admin_cannot_create_vertex(client, user_token_headers):
    resp = client.post(_BASE, json=_VERTEX, headers=user_token_headers)
    assert resp.status_code == 403, resp.text
    _assert_refused(resp)


def test_admin_can_create_vertex(client, admin_token_headers):
    resp = client.post(_BASE, json=_VERTEX, headers=admin_token_headers)
    assert resp.status_code == 200, resp.text


def test_non_admin_cannot_switch_connection_to_vertex(client, user_token_headers):
    created = client.post(_BASE, json=_OPENAI, headers=user_token_headers)
    assert created.status_code == 200, created.text
    resp = client.put(
        f"{_BASE}/config/{created.json()['uuid']}",
        json={"provider": "vertex", "provider_options": _VERTEX["provider_options"]},
        headers=user_token_headers,
    )
    assert resp.status_code == 403, resp.text
    _assert_refused(resp)


def test_non_admin_cannot_test_vertex(client, user_token_headers):
    body = {
        "provider": "vertex",
        "model_name": _VERTEX["model_name"],
        "provider_options": _VERTEX["provider_options"],
    }
    resp = client.post(f"{_BASE}/test", json=body, headers=user_token_headers)
    assert resp.status_code == 403, resp.text
    _assert_refused(resp)


def test_admin_test_of_vertex_is_not_refused(client, admin_token_headers):
    body = {
        "provider": "vertex",
        "model_name": _VERTEX["model_name"],
        "provider_options": _VERTEX["provider_options"],
    }
    resp = client.post(f"{_BASE}/test", json=body, headers=admin_token_headers)
    assert resp.status_code == 200, resp.text
    assert resp.json().get("detail") != ADMIN_ONLY_PROVIDER_CODE

"""Vertex AI through the LLM settings routes: options in, derived endpoint, no key stored.

Vertex signs in with the server's Google credentials, so a configuration carries a project and
a region (``provider_options``) instead of a key or a base URL. These drive the real routes
against the live DB (``provider_options`` column: migration v491) with only the provider call
mocked.
"""

from __future__ import annotations

from unittest.mock import patch

from fastapi import status

_BASE = "/api/llm-settings"
_CONN_MOD = "app.api.endpoints.llm.llm_connection_tests"
_GLOBAL = (
    "https://aiplatform.googleapis.com/v1/projects/my-project-123/locations/global"
    "/endpoints/openapi/chat/completions"
)


def _payload(name: str = "Vertex Cfg", **over: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "name": name,
        "provider": "vertex",
        "model_name": "google/gemini-3.8-flash",
        "max_tokens": 32000,
        "temperature": "0.3",
        "provider_options": {"project_id": "my-project-123"},
    }
    payload.update(over)
    return payload


def test_the_catalog_describes_vertexs_form(client, admin_token_headers):
    providers = client.get(f"{_BASE}/providers", headers=admin_token_headers).json()["providers"]
    vertex = next(p for p in providers if p["provider"] == "vertex")

    assert vertex["credential_kind"] == "gcp_adc"
    assert vertex["discovery"] == "none"
    assert vertex["requires_api_key"] is False
    assert vertex["supports_custom_url"] is False
    assert vertex["note_keys"] == ["llm.note.vertex.credentials"]
    options = {o["name"]: o for o in vertex["options"]}
    assert options["project_id"]["required"] is True
    assert options["region"]["default"] == "global"
    assert "europe-west4" in options["region"]["suggested"]
    others = [p for p in providers if p["provider"] != "vertex"]
    assert all(p["options"] == [] for p in others)


def test_create_stores_options_and_no_key(client, admin_token_headers):
    resp = client.post(_BASE, json=_payload(), headers=admin_token_headers)

    assert resp.status_code == status.HTTP_200_OK, resp.text
    body = resp.json()
    assert body["provider_options"] == {"project_id": "my-project-123", "region": "global"}
    assert body["has_api_key"] is False
    assert body["base_url"] is None
    fetched = client.get(f"{_BASE}/config/{body['uuid']}", headers=admin_token_headers).json()
    assert fetched["provider_options"] == body["provider_options"]


def test_create_refuses_an_api_key_and_a_bad_region(client, admin_token_headers):
    with_key = client.post(_BASE, json=_payload("K", api_key="sk-x"), headers=admin_token_headers)
    bad_region = client.post(
        _BASE,
        json=_payload("R", provider_options={"project_id": "my-project-123", "region": "a.b/c"}),
        headers=admin_token_headers,
    )
    no_project = client.post(
        _BASE, json=_payload("P", provider_options=None), headers=admin_token_headers
    )

    assert with_key.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert bad_region.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert no_project.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert "sk-x" not in with_key.text


def test_update_changes_only_the_named_option(client, admin_token_headers):
    created = client.post(_BASE, json=_payload("Upd"), headers=admin_token_headers).json()

    resp = client.put(
        f"{_BASE}/config/{created['uuid']}",
        json={"provider_options": {"region": "europe-west4"}},
        headers=admin_token_headers,
    )

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert resp.json()["provider_options"] == {
        "project_id": "my-project-123",
        "region": "europe-west4",
    }
    refused = client.put(
        f"{_BASE}/config/{created['uuid']}",
        json={"api_key": "sk-nope"},
        headers=admin_token_headers,
    )
    assert refused.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT


def test_a_saved_configuration_is_tested_against_the_derived_endpoint(client, admin_token_headers):
    created = client.post(_BASE, json=_payload("Dial"), headers=admin_token_headers).json()

    with patch(f"{_CONN_MOD}.LLMService.validate_connection", return_value=(True, "ok")):
        resp = client.post(f"{_BASE}/test-config/{created['uuid']}", headers=admin_token_headers)

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert _GLOBAL in resp.json()["message"]


def test_an_unsaved_test_request_derives_the_endpoint_from_its_options(client, admin_token_headers):
    request = {
        "provider": "vertex",
        "model_name": "google/gemini-3.8-flash",
        "base_url": None,
        "provider_options": {"project_id": "my-project-123", "region": "europe-west4"},
    }

    with patch(f"{_CONN_MOD}.LLMService.validate_connection", return_value=(True, "ok")):
        resp = client.post(f"{_BASE}/test", json=request, headers=admin_token_headers)

    assert resp.status_code == status.HTTP_200_OK, resp.text
    assert (
        "https://europe-west4-aiplatform.googleapis.com/v1/projects/my-project-123"
        in resp.json()["message"]
    )

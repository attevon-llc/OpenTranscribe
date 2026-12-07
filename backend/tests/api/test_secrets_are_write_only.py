"""Stored credentials are write-only: no route or response schema reveals a decrypted secret.

``GET /llm-settings/config/{uuid}/api-key`` used to return the decrypted key so the config
modal could pre-fill it. Discovery, the connection test and real use all read the stored key
server side, so the route had no purpose and was removed (ASR's twin went in #1246).
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi import status

from app.main import app

_BASE = "/api/llm-settings"
_KEY = "sk-write-only-fixture-9f3a"  # gitleaks:allow - fabricated fixture
_SECRETISH = re.compile(r"(api_?key|secret|password|passphrase|credential|private_key)", re.I)

# (schema, property) pairs that are legitimately secret-named but never carry a stored
# secret back: one-time values minted by this very request, or non-secret descriptors.
_ALLOWED = {
    ("MFASetupResponse", "secret"): "TOTP seed minted by this setup call, shown once",
    ("BackupSettings", "passphrase_file"): "a filesystem path, not the passphrase",
    ("AuthConfigStatusResponse", "password_policy_enabled"): "boolean flag",
    ("InvitationAcceptResponse", "can_login_with_password"): "boolean flag",
    ("InvitationLookupResponse", "requires_password"): "boolean flag",
    ("User", "must_change_password"): "boolean flag",
    ("User", "password_changed_at"): "timestamp",
    ("ProviderDefaults", "requires_api_key"): "boolean catalog flag",
    ("ProviderDefaults", "credential_kind"): "catalog enum naming the KIND (api_key/aws/none)",
    ("ProviderPolicyEntry", "shared_credentials"): "list of has_api_key flags, never values",
    ("ProtectedMediaAuthConfig", "hosts_with_stored_credentials"): "host names only",
}


def _refs(node: Any, acc: set[str]) -> None:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref":
                acc.add(value.rsplit("/", 1)[1])
            else:
                _refs(value, acc)
    elif isinstance(node, list):
        for value in node:
            _refs(value, acc)


def _response_schemas(doc: dict[str, Any]) -> set[str]:
    schemas = doc["components"]["schemas"]
    todo: set[str] = set()
    for operations in doc["paths"].values():
        for operation in operations.values():
            if isinstance(operation, dict):
                _refs(operation.get("responses", {}), todo)
    seen: set[str] = set()
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            _refs(schemas[name], todo)
    return seen


def test_no_response_schema_carries_a_secret_field():
    doc = app.openapi()
    schemas = doc["components"]["schemas"]
    offenders = sorted(
        f"{name}.{prop}"
        for name in _response_schemas(doc)
        for prop in schemas[name].get("properties", {})
        if _SECRETISH.search(prop)
        and not prop.startswith("has_")
        and not prop.endswith("_set")
        and (name, prop) not in _ALLOWED
    )
    assert offenders == []


def test_no_route_serves_a_stored_api_key():
    paths = [p for p in app.openapi()["paths"] if "api-key" in p]
    assert paths == []


def test_llm_api_key_route_is_gone(client, user_token_headers):
    created = client.post(
        _BASE,
        json={
            "name": "WriteOnly",
            "provider": "openai",
            "model_name": "gpt-4o-mini",
            "api_key": _KEY,
        },
        headers=user_token_headers,
    ).json()
    resp = client.get(f"{_BASE}/config/{created['uuid']}/api-key", headers=user_token_headers)
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert _KEY not in resp.text


@pytest.mark.parametrize("verb", ["list", "get"])
def test_llm_reads_never_echo_the_key(client, user_token_headers, verb):
    created = client.post(
        _BASE,
        json={"name": f"Echo {verb}", "provider": "openai", "model_name": "m", "api_key": _KEY},
        headers=user_token_headers,
    ).json()
    url = _BASE if verb == "list" else f"{_BASE}/config/{created['uuid']}"
    resp = client.get(url, headers=user_token_headers)
    assert resp.status_code == status.HTTP_200_OK
    assert _KEY not in resp.text
    assert created["has_api_key"] is True


def test_admin_media_source_responses_flag_the_password_never_return_it():
    from app.schemas.admin import MediaSource

    source = MediaSource(id="a1", hostname="media.example.com", password="hunter2")
    dumped = source.model_dump()
    assert "password" not in dumped
    assert dumped["has_password"] is True
    assert "hunter2" not in source.model_dump_json()
    assert MediaSource(id="a2", hostname="media.example.com").has_password is False

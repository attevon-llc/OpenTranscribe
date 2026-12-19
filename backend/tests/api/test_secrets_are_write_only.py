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
_KEY = "sk-write-only-fixture-9f3a"
_SECRETISH = re.compile(r"(api_?key|secret|password|passphrase|credential|private_key)", re.I)

# (schema, property) pairs that are legitimately secret-named but never carry a stored
# secret back: one-time values minted by this very request, or non-secret descriptors.
# A boolean or a date-time property needs no entry: neither can carry a secret
# (``_offenders``), so ``password_changed_at`` passes on every schema that inherits it.
_ALLOWED = {
    ("MFASetupResponse", "secret"): "TOTP seed minted by this setup call, shown once",
    ("BackupSettings", "passphrase_file"): "a filesystem path, not the passphrase",
    ("ProviderDefaults", "credential_kind"): "catalog enum naming the KIND (api_key/aws/none)",
    ("ProviderPolicyEntry", "shared_credentials"): "list of has_api_key flags, never values",
    ("ProtectedMediaAuthConfig", "hosts_with_stored_credentials"): "host names only",
    (
        "SCIMServiceProviderConfig",
        "changePassword",
    ): "RFC 7643 capability object ({supported: bool})",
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


def _is_timestamp(spec: dict[str, Any]) -> bool:
    variants = [v for v in spec.get("anyOf", [spec]) if v.get("type") != "null"]
    return bool(variants) and all(v.get("format") == "date-time" for v in variants)


def _offenders(doc: dict[str, Any]) -> list[str]:
    schemas = doc["components"]["schemas"]
    return sorted(
        f"{name}.{prop}"
        for name in _response_schemas(doc)
        for prop, spec in schemas[name].get("properties", {}).items()
        if _SECRETISH.search(prop)
        and spec.get("type") != "boolean"
        and not _is_timestamp(spec)
        and not prop.startswith("has_")
        and not prop.endswith("_set")
        and (name, prop) not in _ALLOWED
    )


def test_no_response_schema_carries_a_secret_field():
    assert _offenders(app.openapi()) == []


def test_a_secret_named_string_is_flagged_and_a_boolean_flag_is_not():
    doc = {
        "paths": {"/x": {"get": {"responses": {"200": {"$ref": "#/components/schemas/Out"}}}}},
        "components": {
            "schemas": {
                "Out": {
                    "properties": {
                        "api_key": {"type": "string"},
                        "client_secret": {"anyOf": [{"type": "string"}, {"type": "null"}]},
                        "requires_api_key": {"type": "boolean"},
                        "password_changed_at": {
                            "anyOf": [{"type": "string", "format": "date-time"}, {"type": "null"}]
                        },
                        "password_hint": {
                            "anyOf": [
                                {"type": "string", "format": "date-time"},
                                {"type": "string"},
                            ]
                        },
                    }
                }
            }
        },
    }
    assert _offenders(doc) == ["Out.api_key", "Out.client_secret", "Out.password_hint"]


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

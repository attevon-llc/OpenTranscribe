"""The instance-wide synonyms admin routes (#1076 SQ-L): who may call them and how they fail.

The service seam (``apply_state``) is replaced with a recording stand-in: its own behaviour
(file, reload, undo) is proved in ``tests/unit/search/test_synonyms_service.py``. What is asserted
here is the wire contract: the admin gate, the 422 for an oversized or malformed body, and the
status each failure maps to, with no raw failure text on the wire.
"""

from __future__ import annotations

import pytest
from fastapi import status

import app.core.constants.search as search_constants
from app.services.search import synonyms
from app.services.search.synonym_rules import KEY_NEEDS_TERMS
from app.services.search.synonym_rules import SynonymRuleError

URL = "/api/search/synonyms"


@pytest.fixture
def recorded(monkeypatch):
    calls: list[dict] = []

    def fake_apply(client, *, enabled, rules, db, directory=None):
        calls.append({"enabled": enabled, "rules": list(rules)})
        return synonyms.SynonymState(enabled=enabled, rules=tuple(rules))

    monkeypatch.setattr(synonyms, "apply_state", fake_apply)
    return calls


def test_a_plain_user_cannot_read_or_write(client, user_token_headers, recorded):
    assert client.get(URL, headers=user_token_headers).status_code == status.HTTP_403_FORBIDDEN
    body = {"enabled": True, "rules": ["a, b"]}
    put = client.put(URL, json=body, headers=user_token_headers)
    assert put.status_code == status.HTTP_403_FORBIDDEN
    assert recorded == []


def test_an_admin_reads_the_default_off_state_with_the_limits(client, admin_token_headers):
    response = client.get(URL, headers=admin_token_headers)
    assert response.status_code == status.HTTP_200_OK
    data = response.json()
    assert data["enabled"] is False
    assert data["limits"]["max_rules"] == search_constants.SEARCH_SYNONYMS_MAX_RULES


def test_an_admin_save_reaches_the_service_and_echoes_the_state(
    client, admin_token_headers, recorded
):
    response = client.put(
        URL, json={"enabled": True, "rules": ["car, auto"]}, headers=admin_token_headers
    )
    assert response.status_code == status.HTTP_200_OK
    assert recorded == [{"enabled": True, "rules": ["car, auto"]}]
    assert response.json()["rules"] == ["car, auto"]


def test_more_rules_than_the_bound_is_a_422_before_the_service_runs(
    client, admin_token_headers, recorded
):
    rules = [f"a{i}, b{i}" for i in range(search_constants.SEARCH_SYNONYMS_MAX_RULES + 1)]
    response = client.put(URL, json={"enabled": True, "rules": rules}, headers=admin_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert recorded == []


def test_an_unknown_field_is_a_422(client, admin_token_headers, recorded):
    response = client.put(
        URL,
        json={"enabled": True, "rules": [], "path": "../../etc/passwd"},
        headers=admin_token_headers,
    )
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert recorded == []


def test_a_malformed_rule_is_a_422_with_its_code_and_line(client, admin_token_headers, monkeypatch):
    def refuse(*args, **kwargs):
        raise SynonymRuleError(KEY_NEEDS_TERMS, 3)

    monkeypatch.setattr(synonyms, "apply_state", refuse)
    response = client.put(URL, json={"enabled": True, "rules": ["x"]}, headers=admin_token_headers)
    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert response.json()["detail"] == {"code": KEY_NEEDS_TERMS, "line": 3}


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (synonyms.KEY_NEEDS_REBUILD, status.HTTP_409_CONFLICT),
        (synonyms.KEY_UNSUPPORTED, status.HTTP_409_CONFLICT),
        (synonyms.KEY_REFRESH_FAILED, status.HTTP_503_SERVICE_UNAVAILABLE),
        (synonyms.KEY_FILE_UNAVAILABLE, status.HTTP_503_SERVICE_UNAVAILABLE),
    ],
)
def test_service_failures_map_to_a_status_and_a_code_only(
    client, admin_token_headers, monkeypatch, code, expected
):
    def fail(*args, **kwargs):
        raise synonyms.SynonymsUnavailableError(code, "/internal/path/detail")

    monkeypatch.setattr(synonyms, "apply_state", fail)
    response = client.put(
        URL, json={"enabled": True, "rules": ["a, b"]}, headers=admin_token_headers
    )
    assert response.status_code == expected
    assert response.json()["detail"] == {"code": code}
    assert "internal" not in response.text

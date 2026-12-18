"""The settings registry routes (``/api/admin/settings/registry``): sources, writes, tiers.

Pinned here: the tier is super_admin (an admin gets 403); the list holds every registry entry
with its source and never a secret's value; a write to a ``system_settings`` key is stored and
then wins (``source`` ``database``), a clear hands the value back to ``.env`` or the default; a
key another page stores answers 409, a value of the wrong type 422, an unknown name 404, and a
refused write stores nothing. Rows are written inside the test's savepoint.
"""

from __future__ import annotations

import pytest
from fastapi import status

from app.models.system_settings import SystemSettings
from app.services.system import settings_resolver
from app.services.system.settings_registry import REGISTRY

BASE = "/api/admin/settings/registry"

pytestmark = pytest.mark.unit


@pytest.fixture(autouse=True)
def _fresh_env_view():
    settings_resolver.env_set_names.cache_clear()
    yield
    settings_resolver.env_set_names.cache_clear()


def _stored(db, key: str) -> str | None:
    row = db.query(SystemSettings).filter(SystemSettings.key == key).first()
    return None if row is None else row.value


def test_an_admin_who_is_not_super_admin_is_refused(client, admin_token_headers):
    assert client.get(BASE, headers=admin_token_headers).status_code == status.HTTP_403_FORBIDDEN


def test_the_list_holds_every_entry_and_no_secret(client, super_admin_token_headers):
    response = client.get(BASE, headers=super_admin_token_headers)

    assert response.status_code == status.HTTP_200_OK
    items = response.json()["items"]
    assert [i["env_name"] for i in items] == list(REGISTRY)
    secrets = [i for i in items if i["sensitive"]]
    assert secrets, "the registry has secrets"
    assert all(i["value"] is None for i in secrets)
    assert {i["source"] for i in items} <= {"database", "env", "default"}


def test_a_write_is_stored_and_wins_then_a_clear_hands_back(
    client, super_admin_token_headers, db_session
):
    url = f"{BASE}/SEARCH_RRF_RANK_CONSTANT"

    written = client.put(url, json={"value": 61}, headers=super_admin_token_headers)

    assert written.status_code == status.HTTP_200_OK
    assert (written.json()["value"], written.json()["source"]) == (61, "database")
    assert _stored(db_session, "search.rrf_rank_constant") == "61"

    cleared = client.delete(url, headers=super_admin_token_headers)

    assert cleared.status_code == status.HTTP_200_OK
    assert cleared.json()["source"] in {"env", "default"}
    assert _stored(db_session, "search.rrf_rank_constant") is None


@pytest.mark.parametrize(
    ("name", "body", "expected"),
    [
        ("LDAP_PORT", {"value": 636}, status.HTTP_409_CONFLICT),
        ("OPENAI_MODEL_NAME", {"value": "x"}, status.HTTP_409_CONFLICT),
        ("SEARCH_RRF_RANK_CONSTANT", {"value": "many"}, status.HTTP_422_UNPROCESSABLE_CONTENT),
        ("NOT_A_SETTING", {"value": 1}, status.HTTP_404_NOT_FOUND),
    ],
)
def test_a_refused_write_stores_nothing(
    client, super_admin_token_headers, db_session, name, body, expected
):
    before = _stored(db_session, "search.rrf_rank_constant")

    response = client.put(f"{BASE}/{name}", json=body, headers=super_admin_token_headers)

    assert response.status_code == expected
    assert _stored(db_session, "search.rrf_rank_constant") == before

"""``engine.pipeline_backend`` and ``engine.engine_families`` through the admin engine-settings API.

The G2 harness and the coordinator switch the engine on with ``POST /update``; the routing
(``services/engine_switch``) reads the same two rows. These tests pin the round trip, the
validation and that what the API writes is what the router reads.
"""

from __future__ import annotations

import pytest
from fastapi import status

from app.core.constants import DEFAULT_ENGINE_PIPELINE_BACKEND
from app.services.engine_switch import parse_families
from app.services.system_settings_service import get_setting

_BASE = "/api/admin/engine-settings"

pytestmark = pytest.mark.xdist_group("engine_system_settings")


def _update(client, headers, body):
    return client.post(f"{_BASE}/update", json=body, headers=headers)


def test_the_defaults_are_python_and_no_family(client, super_admin_token_headers):
    data = client.get(_BASE, headers=super_admin_token_headers).json()
    assert data["pipeline_backend"] == {
        "value": DEFAULT_ENGINE_PIPELINE_BACKEND,
        "source": "default",
    }
    assert data["engine_families"] == {"value": [], "source": "default"}


def test_the_backend_and_families_round_trip(client, super_admin_token_headers, db_session):
    resp = _update(
        client,
        super_admin_token_headers,
        {"pipeline_backend": "engine", "engine_families": ["whisper", "external"]},
    )
    assert resp.status_code == status.HTTP_200_OK
    body = resp.json()
    assert body["pipeline_backend"] == {"value": "engine", "source": "db"}
    assert body["engine_families"] == {"value": ["external", "whisper"], "source": "db"}
    # What the router reads is what the API wrote.
    assert get_setting(db_session, "engine.pipeline_backend") == "engine"
    assert parse_families(get_setting(db_session, "engine.engine_families")) == {
        "whisper",
        "external",
    }


def test_families_accept_a_comma_separated_string_too(client, super_admin_token_headers):
    resp = _update(client, super_admin_token_headers, {"engine_families": "Parakeet, whisper"})
    assert resp.status_code == status.HTTP_200_OK
    assert resp.json()["engine_families"]["value"] == ["parakeet", "whisper"]


def test_an_empty_list_turns_every_family_off(client, super_admin_token_headers):
    _update(client, super_admin_token_headers, {"engine_families": ["whisper"]})
    resp = _update(client, super_admin_token_headers, {"engine_families": []})
    assert resp.status_code == status.HTTP_200_OK
    assert resp.json()["engine_families"]["value"] == []


@pytest.mark.parametrize(
    "body",
    [
        {"pipeline_backend": "gpu"},
        {"engine_families": ["whisper", "nonsense"]},
        {"engine_families": "whisper;parakeet"},
    ],
)
def test_an_unknown_backend_or_family_is_refused(client, super_admin_token_headers, body):
    assert _update(client, super_admin_token_headers, body).status_code == 422


def test_a_normal_user_cannot_switch_the_engine(client, user_token_headers):
    resp = _update(client, user_token_headers, {"pipeline_backend": "engine"})
    assert resp.status_code == status.HTTP_403_FORBIDDEN


def test_resetting_a_key_returns_to_the_default(client, super_admin_token_headers):
    _update(client, super_admin_token_headers, {"pipeline_backend": "engine"})
    assert (
        client.delete(f"{_BASE}/pipeline_backend", headers=super_admin_token_headers).status_code
        == 204
    )
    data = client.get(_BASE, headers=super_admin_token_headers).json()
    assert data["pipeline_backend"]["source"] == "default"

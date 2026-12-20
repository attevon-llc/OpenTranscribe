"""Handlers that returned bare dicts or ``JSONResponse`` now declare a response model.

Each test calls the real endpoint and validates the body against the model the route
declares (read from the app's own routes, so a drifting model or handler fails here).
Where FastAPI applies the model to the body (``dict`` returns), the test also pins the
keys the frontend reads, since a response model silently drops any field it lacks.
"""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.routing import APIRoute
from pydantic import TypeAdapter

from app.main import app
from tests.fixtures.media_rows import add_media_file

pytestmark = pytest.mark.unit


def declared(method: str, path: str) -> TypeAdapter:
    """The validator for the response model declared on ``method`` ``path``."""
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path == path and method in route.methods:
            assert route.response_model is not None, f"{method} {path} declares no model"
            return TypeAdapter(route.response_model)
    raise AssertionError(f"no route {method} {path}")


# --- SCIM: the model documents a JSONResponse, so it must validate the real body ----------


@pytest.fixture
def scim_headers(db_session, admin_user):
    from app.services.scim import scim_token_service

    _row, plaintext = scim_token_service.issue_token(
        db_session, name="pytest-contract", created_by=int(admin_user.id)
    )
    return {"Authorization": f"Bearer {plaintext}"}


def _scim_get(client, headers, path, template):
    response = client.get(f"/scim/v2{path}", headers=headers)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/scim+json")
    declared("GET", f"/scim/v2{template}").validate_python(response.json())
    return response.json()


def test_scim_user_and_group_bodies_match_their_models(client, scim_headers):
    created = client.post(
        "/scim/v2/Users",
        headers=scim_headers,
        json={"userName": "contract-user@example.com", "displayName": "Contract User"},
    )
    assert created.status_code == 201
    declared("POST", "/scim/v2/Users").validate_python(created.json())

    user_id = created.json()["id"]
    assert _scim_get(client, scim_headers, f"/Users/{user_id}", "/Users/{user_id}")["userName"]
    listing = _scim_get(client, scim_headers, "/Users", "/Users")
    assert listing["totalResults"] >= 1

    group = client.post(
        "/scim/v2/Groups",
        headers=scim_headers,
        json={"displayName": "contract-group", "members": [{"value": user_id}]},
    )
    assert group.status_code == 201
    declared("POST", "/scim/v2/Groups").validate_python(group.json())
    assert [m["value"] for m in group.json()["members"]] == [user_id]
    group_id = group.json()["id"]
    _scim_get(client, scim_headers, f"/Groups/{group_id}", "/Groups/{group_id}")
    _scim_get(client, scim_headers, "/Groups", "/Groups")


def test_scim_discovery_bodies_match_their_models(client, scim_headers):
    config = _scim_get(client, scim_headers, "/ServiceProviderConfig", "/ServiceProviderConfig")
    assert config["patch"] == {"supported": True}
    _scim_get(client, scim_headers, "/ResourceTypes", "/ResourceTypes")
    _scim_get(client, scim_headers, "/ResourceTypes/User", "/ResourceTypes/{resource_id}")
    _scim_get(client, scim_headers, "/Schemas", "/Schemas")
    _scim_get(
        client,
        scim_headers,
        "/Schemas/urn:ietf:params:scim:schemas:core:2.0:User",
        "/Schemas/{schema_id}",
    )


# --- auth ---------------------------------------------------------------------------------


def test_logout_all_body_matches_its_model(client, user_token_headers):
    response = client.post("/api/auth/logout/all", headers=user_token_headers)
    assert response.status_code == 200
    body = declared("POST", "/api/auth/logout/all").validate_python(response.json())
    assert body.sessions_revoked >= 0


def test_logout_body_matches_its_model(client, user_token_headers):
    response = client.post("/api/auth/logout", headers=user_token_headers)
    assert response.status_code == 200
    assert declared("POST", "/api/auth/logout").validate_python(response.json()).message


# --- readiness ----------------------------------------------------------------------------


@pytest.mark.parametrize(("ready", "status_code"), [(True, 200), (False, 503)])
def test_readiness_body_matches_its_model(monkeypatch, ready, status_code):
    from app.api import health

    async def snapshot():
        return {"postgres": "ok", "redis": "ok" if ready else "down"}, ready

    monkeypatch.setattr(health, "_readiness_snapshot", snapshot)
    result = asyncio.run(health.readiness_check())
    body = bytes(result.body).decode() if hasattr(result, "body") else json.dumps(result)
    assert (getattr(result, "status_code", 200)) == status_code
    parsed = declared("GET", "/health/ready").validate_json(body)
    assert parsed.status == ("ready" if ready else "not_ready")
    assert parsed.checks["postgres"] == "ok"


# --- file management: the model filters the dict, so no key the SPA reads may vanish ------


def test_stuck_and_bulk_recovery_keep_every_key(client, admin_token_headers):
    stuck = client.get("/api/files/management/stuck", headers=admin_token_headers)
    assert stuck.status_code == 200
    assert set(stuck.json()) == {"stuck_files", "total_count", "threshold_hours", "next_cursor"}

    recovery = client.post(
        "/api/files/management/cleanup-orphaned",
        params={"dry_run": True},
        headers=admin_token_headers,
    )
    assert recovery.status_code == 200
    assert recovery.json() == {
        "stuck_files_found": recovery.json()["stuck_files_found"],
        "recovered": 0,
        "errors": [],
        "dry_run": True,
    }


def test_force_delete_and_recover_keep_every_key(
    client, admin_token_headers, admin_user, db_session
):
    recovered = add_media_file(db_session, admin_user.id, status="processing")
    response = client.post(f"/api/files/{recovered.uuid}/recover", headers=admin_token_headers)
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"message", "file_id", "new_status", "recovery_attempts"}
    assert response.json()["file_id"] == str(recovered.uuid)

    doomed = add_media_file(db_session, admin_user.id)
    deleted = client.delete(f"/api/files/{doomed.uuid}/force", headers=admin_token_headers)
    assert deleted.status_code == 200, deleted.text
    assert deleted.json() == {"message": "File moved to the trash", "file_uuid": str(doomed.uuid)}


def test_stream_url_keeps_every_key_the_player_reads(
    client, user_token_headers, normal_user, db_session, monkeypatch
):
    monkeypatch.setenv("SKIP_S3", "True")
    media_file = add_media_file(db_session, normal_user.id)
    response = client.get(
        f"/api/files/{media_file.uuid}/stream-url",
        params={"media_type": "video"},
        headers=user_token_headers,
    )
    assert response.status_code == 200, response.text
    assert set(response.json()) == {
        "url",
        "expires_in",
        "content_type",
        "playback",
        "delivery",
        "mime",
        "is_public",
    }


# --- speakers -----------------------------------------------------------------------------


def test_speaker_list_items_validate_and_carry_the_fields_the_spa_reads(
    client, user_token_headers, normal_user, db_session
):
    from app.models.speaker import Speaker

    media_file = add_media_file(db_session, normal_user.id)
    db_session.add(
        Speaker(
            user_id=normal_user.id,
            media_file_id=media_file.id,
            name="SPEAKER_00",
            display_name="Ada",
        )
    )
    db_session.commit()

    response = client.get(
        "/api/speakers", params={"file_uuid": str(media_file.uuid)}, headers=user_token_headers
    )
    assert response.status_code == 200
    items = declared("GET", "/api/speakers").validate_python(response.json())
    assert len(items) == 1
    row = response.json()[0]
    assert row["needsCrossMediaCall"] is True
    assert {"uuid", "name", "display_name", "segment_count", "profile_suggestions"} <= set(row)

    filtered = client.get("/api/speakers", params={"for_filter": True}, headers=user_token_headers)
    assert filtered.status_code == 200
    assert declared("GET", "/api/speakers").validate_python(filtered.json())

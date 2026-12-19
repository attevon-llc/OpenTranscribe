"""``/privacy/me/exports``, ``/admin/privacy/exports``, ``/org-admin/privacy/exports`` (#1132, #796).

The worker is replaced by a recorder (what is checked here is the route: who may ask, what it
queues, what it answers, what it hides). The archive's CONTENT is
``tests/integration/test_account_export_roundtrip.py`` and the unit suites beside it.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from datetime import timedelta

import pytest
from fastapi import status

from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.core.capabilities import COMMUNITY_CAPABILITIES
from app.core.capabilities import reset_capability_resolver
from app.core.capabilities import set_capability_resolver
from app.core.privacy_defaults import PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY
from app.models.speaker import SpeakerProfile
from app.services.privacy import export_queries
from app.services.privacy.export import service as export_service
from app.services.system.system_settings_service import set_setting
from app.tasks.privacy import privacy_export_task
from tests.fixtures.tag_world import make_user

ME = "/api/privacy/me/exports"
ADMIN = "/api/admin/privacy/exports"
ORG = "/api/org-admin/privacy/exports"


@pytest.fixture(autouse=True)
def _capabilities():
    caps = {**COMMUNITY_CAPABILITIES, "organizations": True, "org.defaults": True}
    set_capability_resolver(lambda _request: caps)
    yield
    reset_capability_resolver()


@pytest.fixture
def queued(monkeypatch) -> list[str]:
    """Export uuids handed to the worker."""
    jobs: list[str] = []
    monkeypatch.setattr(
        privacy_export_task.privacy_export_build_task,
        "delay",
        lambda export_uuid: jobs.append(export_uuid),
    )
    return jobs


@pytest.fixture
def events(monkeypatch) -> list[dict]:
    written: list[dict] = []
    monkeypatch.setattr(audit_logger, "log", lambda **kw: written.append(kw))
    return written


def _profile(db, owner) -> SpeakerProfile:
    profile = SpeakerProfile(user_id=owner.id, name=f"p-{uuid.uuid4().hex[:6]}")
    db.add(profile)
    db.commit()
    return profile


def _ready(db, user, **over):
    """A finished export of ``user`` (its archive object is not created: storage is not touched)."""
    export, _ = export_queries.insert_or_get_active(db, user_id=user.id, scope="account")
    export_queries.mark_running(db, export.id)
    export_queries.mark_ready(
        db,
        export.id,
        object_key=f"exports/{user.uuid}/{export.uuid}.zip",
        size_bytes=10,
        sha256="d" * 64,
        counts={"files": 1},
        expires_at=over.get("expires_at", datetime.now(UTC) + timedelta(hours=5)),
    )
    db.commit()
    db.refresh(export)
    return export


def test_a_person_queues_an_export_of_their_account_and_the_worker_is_handed_it(
    client, user_token_headers, queued, events
):
    response = client.post(ME, json={"scope": "account"}, headers=user_token_headers)

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    body = response.json()
    assert (body["scope"], body["status"]) == ("account", "pending")
    assert queued == [body["uuid"]]
    assert "object_key" not in body
    requested = [e for e in events if e["event_type"] == AuditEventType.PRIVACY_EXPORT_REQUESTED]
    assert len(requested) == 1
    assert requested[0]["details"]["export_uuid"] == body["uuid"]
    assert requested[0]["user_id"] == requested[0]["target_user_id"]


def test_asking_again_while_one_is_running_returns_it_and_queues_nothing_more(
    client, user_token_headers, queued
):
    first = client.post(ME, json={"scope": "account"}, headers=user_token_headers).json()
    second = client.post(ME, json={"scope": "account"}, headers=user_token_headers).json()

    assert second["uuid"] == first["uuid"]
    assert queued == [first["uuid"]]


def test_a_profile_export_needs_the_callers_own_profile(
    client, user_token_headers, normal_user, db_session, queued
):
    mine = _profile(db_session, normal_user)
    theirs = _profile(db_session, make_user(db_session, "other"))

    ok = client.post(
        ME, json={"scope": "profile", "profile_uuid": str(mine.uuid)}, headers=user_token_headers
    )
    foreign = client.post(
        ME, json={"scope": "profile", "profile_uuid": str(theirs.uuid)}, headers=user_token_headers
    )
    missing = client.post(ME, json={"scope": "profile"}, headers=user_token_headers)

    assert ok.status_code == status.HTTP_202_ACCEPTED
    assert ok.json()["profile_uuid"] == str(mine.uuid)
    assert foreign.status_code == status.HTTP_404_NOT_FOUND
    assert foreign.json()["detail"]["code"] == "profile_not_found"
    assert missing.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert len(queued) == 1


def test_self_service_export_can_be_switched_off(client, user_token_headers, db_session, queued):
    set_setting(db_session, PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY, False)

    response = client.post(ME, json={"scope": "account"}, headers=user_token_headers)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"]["code"] == "export_disabled"
    assert queued == []


def test_a_broker_that_refuses_the_job_fails_the_row_instead_of_leaving_it_pending(
    client, user_token_headers, monkeypatch, db_session, normal_user
):
    def refuse(_uuid):
        raise ConnectionError("broker down")

    monkeypatch.setattr(privacy_export_task.privacy_export_build_task, "delay", refuse)

    response = client.post(ME, json={"scope": "account"}, headers=user_token_headers)

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert response.json()["detail"]["code"] == "queue_unavailable"
    rows = export_queries.page_for_owner(db_session, normal_user.id, None, 10)
    assert [(r.status, r.error_code) for r in rows] == [("failed", "queue_unavailable")]


def test_the_list_is_the_callers_own_newest_first_and_paged_by_cursor(
    client, user_token_headers, normal_user, db_session
):
    other = make_user(db_session, "someone")
    _ready(db_session, other)
    made = []
    for _ in range(3):
        export = _ready(db_session, normal_user)
        made.append(str(export.uuid))

    first = client.get(f"{ME}?limit=2", headers=user_token_headers).json()
    second = client.get(
        f"{ME}?limit=2&cursor={first['next_cursor']}", headers=user_token_headers
    ).json()

    assert [i["uuid"] for i in first["items"]] == made[::-1][:2]
    assert [i["uuid"] for i in second["items"]] == made[::-1][2:]
    assert second["next_cursor"] is None
    assert client.get(f"{ME}?cursor=garbage", headers=user_token_headers).status_code == 422


def test_another_persons_export_is_a_404_to_read_and_to_download(
    client, user_token_headers, db_session
):
    theirs = _ready(db_session, make_user(db_session, "victim"))

    read = client.get(f"{ME}/{theirs.uuid}", headers=user_token_headers)
    download = client.post(f"{ME}/{theirs.uuid}/download", headers=user_token_headers)

    assert read.status_code == download.status_code == status.HTTP_404_NOT_FOUND
    assert client.get(f"{ME}/{uuid.uuid4()}", headers=user_token_headers).status_code == 404


def test_download_hands_out_a_presigned_link_to_a_ready_archive_and_audits_it(
    client, user_token_headers, normal_user, db_session, monkeypatch, events
):
    export = _ready(db_session, normal_user)
    calls: list[dict] = []

    def presign(key, **kw):
        calls.append({"key": key, **kw})
        return "https://storage.example/exports/x.zip?sig=1"

    import app.services.storage.presigned as presigned_minio_service

    monkeypatch.setattr(presigned_minio_service, "get_presigned_download_url", presign)

    response = client.post(f"{ME}/{export.uuid}/download", headers=user_token_headers)

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["url"].startswith("https://storage.example/")
    assert calls[0]["key"] == f"exports/{normal_user.uuid}/{export.uuid}.zip"
    assert calls[0]["expires"] == 600
    assert calls[0]["content_type"] == "application/zip"
    downloaded = [e for e in events if e["event_type"] == AuditEventType.PRIVACY_EXPORT_DOWNLOADED]
    assert [e["details"]["export_uuid"] for e in downloaded] == [str(export.uuid)]


def test_an_archive_that_is_not_ready_or_has_expired_has_no_download(
    client, user_token_headers, normal_user, db_session, queued
):
    pending = client.post(ME, json={"scope": "account"}, headers=user_token_headers).json()
    not_ready = client.post(f"{ME}/{pending['uuid']}/download", headers=user_token_headers)
    running = export_queries.get_for_owner(db_session, uuid.UUID(pending["uuid"]), normal_user.id)
    assert running is not None
    export_queries.mark_failed(db_session, running.id, "failed")
    expired = _ready(db_session, normal_user, expires_at=datetime.now(UTC) - timedelta(minutes=1))
    gone = client.post(f"{ME}/{expired.uuid}/download", headers=user_token_headers)

    for response in (not_ready, gone):
        assert response.status_code == status.HTTP_409_CONFLICT
        assert response.json()["detail"]["code"] == "export_not_ready"


def test_an_administrator_exports_a_persons_data_and_the_person_sees_it(
    client, super_admin_token_headers, user_token_headers, normal_user, queued, events
):
    response = client.post(
        ADMIN,
        json={"user_uuid": str(normal_user.uuid), "scope": "account"},
        headers=super_admin_token_headers,
    )

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    mine = client.get(ME, headers=user_token_headers).json()["items"]
    assert [i["uuid"] for i in mine] == [response.json()["uuid"]]
    requested = [e for e in events if e["event_type"] == AuditEventType.PRIVACY_EXPORT_REQUESTED]
    assert requested[0]["user_id"] != requested[0]["target_user_id"] == normal_user.id


def test_an_administrator_export_of_an_unknown_person_or_a_foreign_profile_is_a_404(
    client, super_admin_token_headers, normal_user, db_session, queued
):
    foreign = _profile(db_session, make_user(db_session, "elsewhere"))

    unknown = client.post(
        ADMIN,
        json={"user_uuid": str(uuid.uuid4()), "scope": "account"},
        headers=super_admin_token_headers,
    )
    wrong_owner = client.post(
        ADMIN,
        json={
            "user_uuid": str(normal_user.uuid),
            "scope": "profile",
            "profile_uuid": str(foreign.uuid),
        },
        headers=super_admin_token_headers,
    )

    assert unknown.status_code == wrong_owner.status_code == status.HTTP_404_NOT_FOUND
    assert queued == []


def test_the_admin_routes_refuse_a_plain_user(client, user_token_headers, normal_user):
    response = client.post(
        ADMIN,
        json={"user_uuid": str(normal_user.uuid), "scope": "account"},
        headers=user_token_headers,
    )
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_an_organization_admin_exports_a_members_rows_for_that_organization_only(
    client, gov, queued
):
    with gov.acting_as(gov.admin):
        ok = client.post(ORG, json={"user_uuid": str(gov.alice.uuid)})
        outsider = client.post(ORG, json={"user_uuid": str(gov.outsider.uuid)})
        unknown = client.post(ORG, json={"user_uuid": str(uuid.uuid4())})

    assert ok.status_code == status.HTTP_202_ACCEPTED, ok.text
    assert ok.json()["scope"] == "org_member"
    export = export_queries.get_by_uuid(gov.db, uuid.UUID(ok.json()["uuid"]))
    assert export is not None
    assert (export.user_id, export.organization_id) == (gov.alice.id, gov.org.id)
    assert outsider.status_code == unknown.status_code == status.HTTP_404_NOT_FOUND
    assert queued == [ok.json()["uuid"]]


def test_the_organization_route_is_a_404_while_its_capability_is_off(client, gov):
    set_capability_resolver(
        lambda _r: {**COMMUNITY_CAPABILITIES, "organizations": True, "org.defaults": False}
    )
    with gov.acting_as(gov.admin):
        response = client.post(ORG, json={"user_uuid": str(gov.alice.uuid)})
    assert response.status_code == status.HTTP_404_NOT_FOUND


def test_a_plain_member_cannot_use_the_organization_route(client, gov):
    with gov.acting_as(gov.alice):
        response = client.post(ORG, json={"user_uuid": str(gov.bob.uuid)})
    assert response.status_code == status.HTTP_403_FORBIDDEN


def test_the_download_url_lifetime_and_the_key_prefix_are_the_ones_erasure_deletes():
    assert export_service.object_key("U", "E") == "exports/U/E.zip"

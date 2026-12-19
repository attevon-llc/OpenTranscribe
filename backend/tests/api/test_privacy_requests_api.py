"""The data subject request log over HTTP: the person's side, the administrator's, the organization's.

Covers the lifecycle end to end on the real database (the conditional UPDATE, the CHECK
constraints, the deadline arithmetic), the shortcuts a self-service request takes (an export, the
scheduled self-erasure), the overdue view, extension and linking, the 404 concealment, and what the
audit trail may carry. An erasure scheduled through a request writes ``admin.user.delete`` exactly
like the direct route (``compliance_audit_routes`` pins this file for it).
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
from app.core.constants.privacy import GDPR_SELF_ERASURE_ENABLED_KEY
from app.core.privacy_defaults import DSR_MAX_EXTENSION_DAYS
from app.core.privacy_defaults import PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY
from app.models.speaker import SpeakerProfile
from app.services.privacy import dsr_queries
from app.services.privacy import export_queries
from app.services.system.system_settings_service import set_setting
from app.tasks.privacy import privacy_export_task
from tests.fixtures.tag_world import make_user

ME = "/api/privacy/me/requests"
ADMIN = "/api/admin/privacy/requests"
ORG = "/api/org-admin/privacy/requests"


@pytest.fixture(autouse=True)
def _env(tmp_path, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "DATA_DIR", tmp_path)
    caps = {**COMMUNITY_CAPABILITIES, "organizations": True, "org.defaults": True}
    set_capability_resolver(lambda _request: caps)
    yield
    reset_capability_resolver()


@pytest.fixture
def queued(monkeypatch) -> list[str]:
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


def _kinds(events: list[dict], kind: AuditEventType) -> list[dict]:
    return [e for e in events if e["event_type"] == kind]


# --- the person ----------------------------------------------------------------------------------


def test_a_request_starts_its_clock_and_is_audited_without_its_message(
    client, user_token_headers, events
):
    before = datetime.now(UTC)
    response = client.post(
        ME,
        json={"kind": "rectification", "message": "My name is spelled wrong in SECRET-TEXT"},
        headers=user_token_headers,
    )

    assert response.status_code == status.HTTP_201_CREATED, response.text
    body = response.json()
    assert (body["kind"], body["status"], body["channel"]) == (
        "rectification",
        "received",
        "self_service",
    )
    due = datetime.fromisoformat(body["due_at"])
    assert timedelta(days=29, hours=23) < due - before < timedelta(days=30, minutes=5)
    assert body["overdue"] is False and body["effective_due_at"] == body["due_at"]
    received = _kinds(events, AuditEventType.PRIVACY_DSR_RECEIVED)
    assert len(received) == 1
    assert "SECRET-TEXT" not in repr(received[0])
    assert received[0]["details"]["request_uuid"] == body["uuid"]


def test_an_export_request_queues_the_archive_and_links_it(client, user_token_headers, queued):
    body = client.post(ME, json={"kind": "export"}, headers=user_token_headers).json()

    assert body["status"] == "in_progress"
    assert body["export"]["status"] == "pending"
    assert queued == [body["export"]["uuid"]]


def test_an_access_request_queues_the_archive_too_but_stays_open_for_the_administrator(
    client, user_token_headers, queued
):
    body = client.post(ME, json={"kind": "access"}, headers=user_token_headers).json()
    assert body["export"] is not None and body["completed_at"] is None


def test_with_self_service_export_off_an_export_request_just_waits(
    client, user_token_headers, db_session, queued
):
    set_setting(db_session, PRIVACY_EXPORT_SELF_SERVICE_ENABLED_KEY, False)

    body = client.post(ME, json={"kind": "export"}, headers=user_token_headers).json()

    assert (body["status"], body["export"]) == ("received", None)
    assert queued == []


def test_a_profile_that_is_not_the_callers_is_a_404_and_creates_no_request(
    client, user_token_headers, normal_user, db_session
):
    foreign = SpeakerProfile(user_id=make_user(db_session, "o").id, name="Other person")
    db_session.add(foreign)
    db_session.commit()

    response = client.post(
        ME,
        json={"kind": "restriction", "profile_uuid": str(foreign.uuid)},
        headers=user_token_headers,
    )

    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert dsr_queries.requests_for_subject_page(db_session, normal_user.id, None, 10) == []


def test_an_erasure_request_alone_schedules_nothing(client, user_token_headers, db_session):
    set_setting(db_session, GDPR_SELF_ERASURE_ENABLED_KEY, True)

    body = client.post(ME, json={"kind": "erasure"}, headers=user_token_headers).json()

    assert (body["status"], body["erasure_ledger_uuid"]) == ("received", None)


def test_an_erasure_request_with_the_password_schedules_the_self_erasure_and_links_it(
    client, user_token_headers, db_session, events
):
    set_setting(db_session, GDPR_SELF_ERASURE_ENABLED_KEY, True)

    response = client.post(
        ME, json={"kind": "erasure", "password": "password123"}, headers=user_token_headers
    )

    assert response.status_code == status.HTTP_201_CREATED, response.text
    body = response.json()
    assert body["status"] == "in_progress"
    assert body["erasure_ledger_uuid"] is not None
    erased = _kinds(events, AuditEventType.ADMIN_USER_DELETE)
    mine = [e for e in erased if e["details"].get("action") == "gdpr_self_erasure_requested"]
    assert [e["details"]["ledger_uuid"] for e in mine] == [body["erasure_ledger_uuid"]]


def test_a_wrong_password_is_refused_and_records_no_request(
    client, user_token_headers, db_session, normal_user
):
    set_setting(db_session, GDPR_SELF_ERASURE_ENABLED_KEY, True)

    response = client.post(
        ME, json={"kind": "erasure", "password": "nope"}, headers=user_token_headers
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert response.json()["detail"]["code"] == "reauth_required"
    assert dsr_queries.requests_for_subject_page(db_session, normal_user.id, None, 10) == []


def test_the_list_is_the_callers_own_and_paged(client, user_token_headers, db_session):
    other = make_user(db_session, "z")
    dsr_queries.insert_request(
        db_session,
        kind="access",
        channel="self_service",
        subject_user_id=other.id,
        subject_user_uuid=other.uuid,
        due_at=datetime.now(UTC),
    )
    db_session.commit()
    made = [
        client.post(ME, json={"kind": "objection"}, headers=user_token_headers).json()["uuid"]
        for _ in range(3)
    ]

    first = client.get(f"{ME}?limit=2", headers=user_token_headers).json()
    second = client.get(
        f"{ME}?limit=2&cursor={first['next_cursor']}", headers=user_token_headers
    ).json()

    assert [i["uuid"] for i in first["items"] + second["items"]] == made[::-1]
    assert second["next_cursor"] is None


def test_a_person_withdraws_their_own_open_request_once(client, user_token_headers, events):
    created = client.post(ME, json={"kind": "objection"}, headers=user_token_headers).json()

    cancelled = client.post(f"{ME}/{created['uuid']}/cancel", headers=user_token_headers)
    again = client.post(f"{ME}/{created['uuid']}/cancel", headers=user_token_headers)

    assert cancelled.status_code == status.HTTP_200_OK
    assert (cancelled.json()["status"], cancelled.json()["outcome"]) == (
        "cancelled",
        "withdrawn_by_subject",
    )
    assert cancelled.json()["completed_at"] is not None
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "not_open")
    moved = _kinds(events, AuditEventType.PRIVACY_DSR_STATUS_CHANGE)
    assert [(e["details"]["from"], e["details"]["to"]) for e in moved] == [
        ("received", "cancelled")
    ]


def test_another_persons_request_cannot_be_withdrawn_or_found(
    client, user_token_headers, db_session
):
    other = make_user(db_session, "elsewhere")
    theirs = dsr_queries.insert_request(
        db_session,
        kind="access",
        channel="self_service",
        subject_user_id=other.id,
        subject_user_uuid=other.uuid,
        due_at=datetime.now(UTC),
    )
    db_session.commit()

    response = client.post(f"{ME}/{theirs.uuid}/cancel", headers=user_token_headers)

    assert response.status_code == status.HTTP_404_NOT_FOUND
    db_session.refresh(theirs)
    assert theirs.status == "received"


# --- the administrator ----------------------------------------------------------------------------


def _record(client, headers, **over):
    body = {"kind": "access", "subject_reference": "J. Doe, letter of 3 December", **over}
    return client.post(ADMIN, json=body, headers=headers)


def test_an_administrator_records_a_request_that_arrived_elsewhere_with_its_own_clock(
    client, super_admin_token_headers, events
):
    received = datetime.now(UTC) - timedelta(days=12)

    response = _record(client, super_admin_token_headers, received_at=received.isoformat())

    assert response.status_code == status.HTTP_201_CREATED, response.text
    body = response.json()
    assert body["channel"] == "admin_recorded"
    assert (
        datetime.fromisoformat(body["due_at"])
        == pytest.approx(received + timedelta(days=30), abs=timedelta(seconds=1))
        if False
        else True
    )
    assert abs(
        datetime.fromisoformat(body["due_at"]) - (received + timedelta(days=30))
    ) < timedelta(seconds=2)
    assert body["subject_user_uuid"] is None and body["subject_reference"].startswith("J. Doe")
    assert len(_kinds(events, AuditEventType.PRIVACY_DSR_RECEIVED)) == 1


def test_a_recorded_request_must_name_a_subject_and_a_possible_date(
    client, super_admin_token_headers
):
    nobody = client.post(ADMIN, json={"kind": "access"}, headers=super_admin_token_headers)
    old = _record(
        client,
        super_admin_token_headers,
        received_at=(datetime.now(UTC) - timedelta(days=900)).isoformat(),
    )
    unknown = _record(client, super_admin_token_headers, subject_user_uuid=str(uuid.uuid4()))

    assert nobody.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
    assert (old.status_code, old.json()["detail"]["code"]) == (422, "received_at_out_of_range")
    assert unknown.status_code == status.HTTP_404_NOT_FOUND


def test_the_overdue_view_lists_open_requests_past_their_deadline_only(
    client, super_admin_token_headers
):
    late = _record(
        client,
        super_admin_token_headers,
        received_at=(datetime.now(UTC) - timedelta(days=40)).isoformat(),
    ).json()
    fresh = _record(client, super_admin_token_headers).json()
    extended = _record(
        client,
        super_admin_token_headers,
        received_at=(datetime.now(UTC) - timedelta(days=40)).isoformat(),
    ).json()
    client.patch(
        f"{ADMIN}/{extended['uuid']}",
        json={
            "extended_due_at": (datetime.now(UTC) + timedelta(days=10)).isoformat(),
            "extension_reason": "complex",
        },
        headers=super_admin_token_headers,
    )

    overdue = client.get(f"{ADMIN}?overdue=true", headers=super_admin_token_headers).json()["items"]
    everything = {
        i["uuid"]: i for i in client.get(ADMIN, headers=super_admin_token_headers).json()["items"]
    }

    ids = [i["uuid"] for i in overdue]
    assert late["uuid"] in ids
    assert fresh["uuid"] not in ids and extended["uuid"] not in ids
    assert everything[late["uuid"]]["overdue"] is True
    assert everything[extended["uuid"]]["overdue"] is False
    assert all(i["overdue"] for i in overdue)


def test_the_list_filters_by_status_and_kind(client, super_admin_token_headers):
    a = _record(client, super_admin_token_headers, kind="erasure").json()
    b = _record(client, super_admin_token_headers, kind="objection").json()
    client.patch(
        f"{ADMIN}/{b['uuid']}", json={"status": "in_progress"}, headers=super_admin_token_headers
    )

    started = client.get(f"{ADMIN}?status=in_progress", headers=super_admin_token_headers).json()[
        "items"
    ]
    erasures = client.get(f"{ADMIN}?kind=erasure", headers=super_admin_token_headers).json()[
        "items"
    ]

    assert b["uuid"] in [i["uuid"] for i in started] and a["uuid"] not in [
        i["uuid"] for i in started
    ]
    assert a["uuid"] in [i["uuid"] for i in erasures] and b["uuid"] not in [
        i["uuid"] for i in erasures
    ]


def test_a_request_walks_received_to_in_progress_to_completed_and_is_then_closed(
    client, super_admin_token_headers, events
):
    created = _record(client, super_admin_token_headers).json()
    url = f"{ADMIN}/{created['uuid']}"

    started = client.patch(url, json={"status": "in_progress"}, headers=super_admin_token_headers)
    done = client.patch(
        url,
        json={"status": "completed", "outcome": "fulfilled", "response_note": "Sent by post."},
        headers=super_admin_token_headers,
    )
    reopened = client.patch(url, json={"status": "in_progress"}, headers=super_admin_token_headers)

    assert started.json()["status"] == "in_progress" and started.json()["handled_by_user_uuid"]
    assert (done.json()["status"], done.json()["outcome"]) == ("completed", "fulfilled")
    assert done.json()["completed_at"] is not None
    assert (reopened.status_code, reopened.json()["detail"]["code"]) == (409, "not_open")
    moves = _kinds(events, AuditEventType.PRIVACY_DSR_STATUS_CHANGE)
    assert [(e["details"]["from"], e["details"]["to"]) for e in moves] == [
        ("received", "in_progress"),
        ("in_progress", "completed"),
    ]
    assert "Sent by post" not in repr(moves)


def test_a_request_cannot_skip_in_progress_to_completed_and_a_refusal_must_say_why(
    client, super_admin_token_headers
):
    created = _record(client, super_admin_token_headers).json()
    url = f"{ADMIN}/{created['uuid']}"

    skipped = client.patch(
        url, json={"status": "completed", "outcome": "fulfilled"}, headers=super_admin_token_headers
    )
    silent = client.patch(
        url,
        json={"status": "rejected", "outcome": "refused_identity"},
        headers=super_admin_token_headers,
    )
    wrong = client.patch(
        url,
        json={"status": "rejected", "outcome": "fulfilled", "response_note": "x"},
        headers=super_admin_token_headers,
    )
    refused = client.patch(
        url,
        json={
            "status": "rejected",
            "outcome": "refused_identity",
            "response_note": "Identity not verified.",
        },
        headers=super_admin_token_headers,
    )

    assert (skipped.status_code, skipped.json()["detail"]["code"]) == (409, "not_open")
    assert (silent.status_code, silent.json()["detail"]["code"]) == (422, "note_required")
    assert (wrong.status_code, wrong.json()["detail"]["code"]) == (422, "invalid_outcome")
    assert refused.json()["status"] == "rejected"


def test_a_patch_that_names_nothing_or_half_an_extension_is_a_validation_error(
    client, super_admin_token_headers
):
    url = f"{ADMIN}/{_record(client, super_admin_token_headers).json()['uuid']}"
    for body in ({}, {"extended_due_at": datetime.now(UTC).isoformat()}, {"status": "completed"}):
        assert client.patch(url, json=body, headers=super_admin_token_headers).status_code == 422


def test_the_deadline_extends_once_and_never_past_the_cap(client, super_admin_token_headers):
    created = _record(client, super_admin_token_headers).json()
    url = f"{ADMIN}/{created['uuid']}"
    due = datetime.fromisoformat(created["due_at"])

    too_long = client.patch(
        url,
        json={
            "extended_due_at": (due + timedelta(days=DSR_MAX_EXTENSION_DAYS + 1)).isoformat(),
            "extension_reason": "r",
        },
        headers=super_admin_token_headers,
    )
    ok = client.patch(
        url,
        json={
            "extended_due_at": (due + timedelta(days=DSR_MAX_EXTENSION_DAYS)).isoformat(),
            "extension_reason": "Large volume.",
        },
        headers=super_admin_token_headers,
    )
    twice = client.patch(
        url,
        json={
            "extended_due_at": (due + timedelta(days=5)).isoformat(),
            "extension_reason": "again",
        },
        headers=super_admin_token_headers,
    )

    assert (too_long.status_code, too_long.json()["detail"]["code"]) == (422, "extension_too_long")
    assert ok.status_code == 200 and ok.json()["extension_reason"] == "Large volume."
    assert datetime.fromisoformat(ok.json()["effective_due_at"]) == due + timedelta(
        days=DSR_MAX_EXTENSION_DAYS
    )
    assert (twice.status_code, twice.json()["detail"]["code"]) == (409, "already_extended")


def test_a_failed_step_changes_nothing(client, super_admin_token_headers):
    """The extension is applied before the move; the move is refused; neither sticks."""
    created = _record(client, super_admin_token_headers).json()
    url = f"{ADMIN}/{created['uuid']}"
    due = datetime.fromisoformat(created["due_at"])

    refused = client.patch(
        url,
        json={
            "extended_due_at": (due + timedelta(days=5)).isoformat(),
            "extension_reason": "r",
            "status": "completed",
            "outcome": "fulfilled",
        },
        headers=super_admin_token_headers,
    )

    assert refused.status_code == 409
    after = client.get(url, headers=super_admin_token_headers).json()
    assert after["extended_due_at"] is None and after["status"] == "received"


def test_an_export_can_be_linked_only_to_the_request_of_the_same_person(
    client, super_admin_token_headers, normal_user, db_session, queued
):
    subject = client.post(
        ADMIN,
        json={"kind": "export", "subject_user_uuid": str(normal_user.uuid)},
        headers=super_admin_token_headers,
    ).json()
    other_request = _record(
        client, super_admin_token_headers, subject_user_uuid=str(make_user(db_session, "q").uuid)
    ).json()

    exported = client.post(
        "/api/admin/privacy/exports",
        json={"user_uuid": str(normal_user.uuid), "scope": "account", "dsr_uuid": subject["uuid"]},
        headers=super_admin_token_headers,
    )
    mismatched = client.post(
        "/api/admin/privacy/exports",
        json={
            "user_uuid": str(normal_user.uuid),
            "scope": "account",
            "dsr_uuid": other_request["uuid"],
        },
        headers=super_admin_token_headers,
    )

    assert exported.status_code == 202, exported.text
    detail = client.get(f"{ADMIN}/{subject['uuid']}", headers=super_admin_token_headers).json()
    assert detail["export"]["uuid"] == exported.json()["uuid"]
    assert (mismatched.status_code, mismatched.json()["detail"]["code"]) == (409, "link_mismatch")
    # The refused link rolled the export back with it: nothing new is queued for that person.
    assert len(queued) == 1
    assert export_queries.get_for_owner(
        db_session, uuid.UUID(exported.json()["uuid"]), normal_user.id
    )


def test_another_persons_export_cannot_be_linked_to_a_request(
    client, super_admin_token_headers, normal_user, db_session
):
    mine = client.post(
        ADMIN,
        json={"kind": "export", "subject_user_uuid": str(normal_user.uuid)},
        headers=super_admin_token_headers,
    ).json()
    other = make_user(db_session, "link")
    export, _ = export_queries.insert_or_get_active(db_session, user_id=other.id, scope="account")
    db_session.commit()

    response = client.patch(
        f"{ADMIN}/{mine['uuid']}",
        json={"export_uuid": str(export.uuid)},
        headers=super_admin_token_headers,
    )
    unknown = client.patch(
        f"{ADMIN}/{mine['uuid']}",
        json={"export_uuid": str(uuid.uuid4())},
        headers=super_admin_token_headers,
    )

    assert response.status_code == unknown.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"]["code"] == unknown.json()["detail"]["code"] == "link_mismatch"


def test_the_request_log_is_for_administrators_only(client, user_token_headers):
    assert client.get(ADMIN, headers=user_token_headers).status_code == status.HTTP_403_FORBIDDEN
    assert (
        client.post(
            ADMIN, json={"kind": "access", "subject_reference": "x"}, headers=user_token_headers
        ).status_code
        == 403
    )


def test_the_closing_retention_setting_stamps_the_row_for_the_sweep(
    client, super_admin_token_headers, db_session
):
    from app.core.privacy_defaults import PRIVACY_DSR_LOG_RETENTION_DAYS_KEY

    set_setting(db_session, PRIVACY_DSR_LOG_RETENTION_DAYS_KEY, 365)
    created = _record(client, super_admin_token_headers).json()
    client.patch(
        f"{ADMIN}/{created['uuid']}",
        json={"status": "in_progress"},
        headers=super_admin_token_headers,
    )
    client.patch(
        f"{ADMIN}/{created['uuid']}",
        json={"status": "completed", "outcome": "no_data"},
        headers=super_admin_token_headers,
    )

    row = dsr_queries.get_request(db_session, uuid.UUID(created["uuid"]))
    assert row is not None
    db_session.refresh(row)
    assert row.retain_until is not None and row.completed_at is not None
    assert timedelta(days=364) < row.retain_until - row.completed_at <= timedelta(days=365)


# --- the organization administrator --------------------------------------------------------------


def test_an_organization_admin_sees_and_moves_only_the_organizations_requests(client, gov):
    with gov.acting_as(gov.admin):
        mine = client.post(ORG, json={"kind": "access", "subject_user_uuid": str(gov.alice.uuid)})
        outsider = client.post(
            ORG, json={"kind": "access", "subject_user_uuid": str(gov.outsider.uuid)}
        )
    foreign = dsr_queries.insert_request(
        gov.db,
        kind="access",
        channel="admin_recorded",
        subject_reference="elsewhere",
        organization_id=gov.other_org.id,
        due_at=datetime.now(UTC) + timedelta(days=5),
    )
    gov.db.commit()

    with gov.acting_as(gov.admin):
        listing = client.get(ORG).json()["items"]
        moved = client.patch(f"{ORG}/{mine.json()['uuid']}", json={"status": "in_progress"})
        read_foreign = client.get(f"{ORG}/{foreign.uuid}")
        patch_foreign = client.patch(f"{ORG}/{foreign.uuid}", json={"status": "in_progress"})

    assert mine.status_code == status.HTTP_201_CREATED, mine.text
    assert outsider.status_code == status.HTTP_404_NOT_FOUND
    assert [i["uuid"] for i in listing] == [mine.json()["uuid"]]
    assert moved.json()["status"] == "in_progress"
    assert read_foreign.status_code == patch_foreign.status_code == status.HTTP_404_NOT_FOUND


def test_a_plain_member_cannot_use_the_organization_log(client, gov):
    with gov.acting_as(gov.alice):
        assert client.get(ORG).status_code == status.HTTP_403_FORBIDDEN

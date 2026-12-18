"""Recording a profile's consent, reading it back, and the lists around it (issue #1132, lane L3).

The owner (or an administrator) records a consent against the notice in force; the profile becomes
``granted`` and one append-only record is written with its purpose, lawful basis, method and the
notice's key, version and sha256. Another user's profile is a 404 (never a 403), a stale notice is a
409, and the record never carries free text into the audit trail.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime
from typing import Any

import pytest
from fastapi import status

from app.api.endpoints.privacy import privacy_consent
from app.core import privacy_defaults as d
from app.models.speaker import SpeakerProfile
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.privacy import notices

pytestmark = pytest.mark.xdist_group("privacy_system_settings")

KEY = d.NOTICE_UPLOAD_STATEMENT  # the default profile notice too
BASE = "/api/privacy/consent"


@pytest.fixture
def audited(monkeypatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []
    monkeypatch.setattr(privacy_consent.audit_logger, "log", lambda **kw: seen.append(kw))
    return seen


@pytest.fixture
def scope_events(monkeypatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "app.services.live.voiceprint_events.publish_scope_changed", lambda **kw: sent.append(kw)
    )
    return sent


def _profile(actor, **kw: Any) -> SpeakerProfile:
    profile = SpeakerProfile(
        uuid=uuid.uuid4(), user_id=actor.user.id, name=f"P-{uuid.uuid4().hex[:6]}", **kw
    )
    actor.db.add(profile)
    actor.db.commit()
    return profile


def _body(db, **override: Any) -> dict[str, Any]:
    notice = notices.effective_notice(db, KEY)
    body: dict[str, Any] = {
        "purpose": "cross_recording_identification",
        "method": "subject_self",
        "notice": {"key": KEY, "version": notice.version, "sha256": notice.sha256},
    }
    return body | override


def _grant(actor, profile, **override: Any):
    return actor.post(f"{BASE}/profiles/{profile.uuid}/grant", json=_body(actor.db, **override))


def _records(db, profile) -> list[VoiceprintConsentRecord]:
    db.expire_all()
    return list(
        db.query(VoiceprintConsentRecord)
        .filter(VoiceprintConsentRecord.speaker_profile_id == profile.id)
        .order_by(VoiceprintConsentRecord.id)
        .all()
    )


def test_the_owner_grants_and_the_profile_becomes_granted_with_one_record(as_owner, scope_events):
    profile = _profile(as_owner)
    assert profile.consent_state == "unspecified"

    response = _grant(as_owner, profile, evidence_reference="  note 7 ")

    assert response.status_code == status.HTTP_201_CREATED, response.text
    body = response.json()
    (record,) = _records(as_owner.db, profile)
    current = notices.effective_notice(as_owner.db, KEY)
    assert body["uuid"] == str(record.uuid)
    assert (body["action"], body["purpose"], body["method"]) == (
        "grant",
        "cross_recording_identification",
        "subject_self",
    )
    assert (record.notice_key, record.notice_version, record.notice_sha256) == (
        KEY,
        current.version,
        current.sha256,
    )
    assert record.lawful_basis == "consent"  # the instance default
    assert record.evidence_reference == "note 7"
    assert record.recorded_by_user_id == as_owner.user.id
    as_owner.db.refresh(profile)
    assert (profile.consent_state, profile.consent_record_id) == ("granted", record.id)
    assert len(scope_events) == 1  # open live sessions re-read their scope


def test_the_lawful_basis_may_be_named_per_record(as_owner):
    profile = _profile(as_owner)

    assert _grant(as_owner, profile, lawful_basis="explicit_consent").status_code == 201

    assert _records(as_owner.db, profile)[0].lawful_basis == "explicit_consent"


def test_a_stale_notice_is_a_409_and_writes_nothing(as_owner, scope_events):
    profile = _profile(as_owner)
    body = _body(as_owner.db)
    body["notice"]["sha256"] = "0" * 64

    response = as_owner.post(f"{BASE}/profiles/{profile.uuid}/grant", json=body)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {"code": "consent_notice_outdated"}
    assert _records(as_owner.db, profile) == []
    as_owner.db.refresh(profile)
    assert profile.consent_state == "unspecified"
    assert scope_events == []


def test_the_profile_notice_in_force_is_the_one_the_settings_name(as_owner):
    from tests.fixtures.privacy_switches import upsert_system_setting

    profile = _profile(as_owner)
    upsert_system_setting(
        as_owner.db, d.PRIVACY_PROFILE_NOTICE_KEY_KEY, d.NOTICE_US_BIOMETRIC_RELEASE
    )

    assert _grant(as_owner, profile).status_code == status.HTTP_409_CONFLICT  # the old key


def test_a_written_release_needs_its_evidence_reference(as_owner):
    profile = _profile(as_owner)

    missing = _grant(as_owner, profile, method="written_release_on_file")
    given = _grant(
        as_owner, profile, method="written_release_on_file", evidence_reference="release R-123"
    )

    assert missing.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert missing.json()["detail"] == {"code": "invalid_consent_method"}
    assert given.status_code == status.HTTP_201_CREATED


def test_only_an_administrator_may_record_admin_recorded(as_owner, admin_token_headers, client):
    profile = _profile(as_owner)

    by_owner = _grant(as_owner, profile, method="admin_recorded")
    by_admin = client.post(
        f"{BASE}/profiles/{profile.uuid}/grant",
        json=_body(as_owner.db, method="admin_recorded"),
        headers=admin_token_headers,
    )

    assert by_owner.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY
    assert by_admin.status_code == status.HTTP_201_CREATED, by_admin.text
    assert _records(as_owner.db, profile)[0].method == "admin_recorded"


def test_a_restricted_profile_cannot_be_granted_until_the_restriction_is_lifted(as_owner):
    profile = _profile(as_owner, restricted_at=datetime.now(UTC))

    response = _grant(as_owner, profile)

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {"code": "profile_restricted"}
    assert _records(as_owner.db, profile) == []


def test_a_sharing_grant_is_its_own_record_and_does_not_make_the_profile_granted(as_owner):
    profile = _profile(as_owner)

    assert _grant(as_owner, profile, purpose="profile_sharing").status_code == 201

    as_owner.db.refresh(profile)
    assert profile.consent_state == "unspecified"
    assert profile.consent_record_id is None
    assert [r.purpose for r in _records(as_owner.db, profile)] == ["profile_sharing"]


def test_another_users_profile_is_a_404_for_read_and_write(as_owner, as_guest):
    profile = _profile(as_owner)

    assert _grant(as_guest, profile).status_code == status.HTTP_404_NOT_FOUND
    assert as_guest.get(f"{BASE}/profiles/{profile.uuid}").status_code == status.HTTP_404_NOT_FOUND
    assert _records(as_owner.db, profile) == []


def test_an_unknown_profile_is_a_404(as_owner):
    assert as_owner.get(f"{BASE}/profiles/{uuid.uuid4()}").status_code == status.HTTP_404_NOT_FOUND


def test_a_grant_is_audited_with_ids_and_codes_and_no_free_text(as_owner, audited):
    profile = _profile(as_owner)

    assert _grant(as_owner, profile, evidence_reference="secret release text").status_code == 201

    (event,) = [e for e in audited if e["event_type"].value == "privacy.consent.grant"]
    assert event["user_id"] == as_owner.user.id
    assert event["details"]["profile_uuid"] == str(profile.uuid)
    assert event["details"]["purpose"] == "cross_recording_identification"
    assert event["details"]["notice"] == KEY
    assert "secret release text" not in repr(event)
    assert profile.name not in repr(event)


def test_reading_a_profile_shows_the_state_the_current_record_and_the_history_newest_first(
    as_owner,
):
    profile = _profile(as_owner)
    for _ in range(3):
        assert _grant(as_owner, profile).status_code == 201

    page = as_owner.get(f"{BASE}/profiles/{profile.uuid}?limit=2").json()

    assert page["state"] == "granted"
    assert page["restricted"] is False
    assert page["notice_key"] == KEY
    assert page["consent_required"] is False
    ids = [r["uuid"] for r in page["records"]]
    assert len(ids) == 2 and page["next_cursor"] is not None
    assert page["current_record"]["uuid"] == str(_records(as_owner.db, profile)[-1].uuid)
    assert ids[0] == page["current_record"]["uuid"]  # newest first
    nxt = as_owner.get(
        f"{BASE}/profiles/{profile.uuid}?limit=2&cursor={page['next_cursor']}"
    ).json()
    assert len(nxt["records"]) == 1 and nxt["next_cursor"] is None
    assert nxt["records"][0]["uuid"] not in ids


def test_a_bad_cursor_is_a_422(as_owner):
    profile = _profile(as_owner)

    response = as_owner.get(f"{BASE}/profiles/{profile.uuid}?cursor=not-a-cursor")

    assert response.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_a_consent_given_against_older_text_is_flagged_outdated(as_owner):
    profile = _profile(as_owner)
    assert _grant(as_owner, profile).status_code == 201
    notices.set_override(as_owner.db, KEY, "acme-2", "Newer words.")

    page = as_owner.get(f"{BASE}/profiles/{profile.uuid}").json()

    assert page["state"] == "granted"  # the consent stands
    assert page["notice_outdated"] is True


def test_my_summary_counts_my_profiles_and_files_by_state(as_owner, as_guest):
    mine_granted, _ = _profile(as_owner), _profile(as_owner)
    _profile(as_guest)
    assert _grant(as_owner, mine_granted).status_code == 201

    summary = as_owner.get(f"{BASE}/me").json()

    assert summary["profiles"]["granted"] == 1
    assert summary["profiles"]["unspecified"] == 1
    assert {r["state"] for r in summary["profile_rows"]["items"]} == {"granted", "unspecified"}
    assert len(summary["profile_rows"]["items"]) == 2  # never the other user's
    assert summary["consent_required"] is False
    # The notice an upload form shows: a non-admin cannot read the setting that names it.
    assert summary["upload_notice_key"] == KEY


def test_my_summary_counts_only_files_the_owner_can_see(as_owner):
    """A trashed or quarantined recording is not on the owner's read surfaces (file_availability,
    #1101), so it is not in their consent counts either: a quarantined file used to be counted."""
    from tests.fixtures.speaker_cleanup_seams import make_file

    live, trashed, quarantined = (make_file(as_owner.db, as_owner.user) for _ in range(3))
    trashed.deleted_at = datetime.now(UTC)  # ck_media_file_trash_state: a whole trash state
    trashed.purge_after = datetime.now(UTC)
    trashed.trash_origin = "user"
    quarantined.is_quarantined = True
    as_owner.db.commit()

    files = as_owner.get(f"{BASE}/me").json()["files"]

    assert files["unspecified"] == 1, files
    assert live.voiceprint_consent == "unspecified"


def test_the_admin_list_pages_every_profile_and_filters_by_state(
    as_owner, as_guest, super_admin_token_headers, client
):
    a, b = _profile(as_owner), _profile(as_owner)
    c = _profile(as_guest)
    assert _grant(as_owner, a).status_code == 201

    everything = client.get("/api/admin/privacy/consent?limit=2", headers=super_admin_token_headers)
    granted = client.get(
        "/api/admin/privacy/consent?state=granted", headers=super_admin_token_headers
    )

    assert everything.status_code == 200
    page = everything.json()
    assert len(page["items"]) == 2 and page["next_cursor"] is not None
    assert [r["profile_uuid"] for r in granted.json()["items"]] == [str(a.uuid)]
    all_uuids = {str(a.uuid), str(b.uuid), str(c.uuid)}
    seen = {r["profile_uuid"] for r in page["items"]}
    more = client.get(
        f"/api/admin/privacy/consent?limit=100&cursor={page['next_cursor']}",
        headers=super_admin_token_headers,
    ).json()
    seen |= {r["profile_uuid"] for r in more["items"]}
    assert all_uuids <= seen


def test_the_admin_list_is_for_super_admins_and_the_org_list_is_off_without_organizations(
    user_token_headers, client
):
    assert client.get("/api/admin/privacy/consent", headers=user_token_headers).status_code == 403
    # A community install has no organizations: the capability is off, so the route is not there.
    assert (
        client.get("/api/org-admin/privacy/consent", headers=user_token_headers).status_code == 404
    )


def test_reading_a_profiles_consent_is_recorded_in_the_profile_access_log(as_owner, monkeypatch):
    profile = _profile(as_owner)
    views: list[dict[str, Any]] = []

    def record(db, request, **kw: Any) -> bool:
        views.append(kw)
        return True

    monkeypatch.setattr(privacy_consent.profile_access_log, "record_profile_view", record)

    response = as_owner.get(f"{BASE}/profiles/{profile.uuid}")

    assert response.status_code == status.HTTP_200_OK, response.text
    assert len(views) == 1
    assert views[0]["profile"].id == profile.id
    assert views[0]["actor"].id == as_owner.user.id
    assert views[0]["surface"] == "consent"

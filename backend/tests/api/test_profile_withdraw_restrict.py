"""``POST /privacy/profiles/{uuid}/withdraw-consent`` and ``PUT .../restriction`` (issue #1132, L2).

Who may act (owner, org admin; anyone else 404), what is written (state, an append-only record,
audit events), and what is queued (a ``profile`` purge with the speaker snapshot and the
``withdrawal`` reason). The deletion itself is the purge's, tested end to end in
``tests/integration/test_consent_withdraw_purges.py``.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import status

from app.models.media import Task
from app.models.speaker import SpeakerProfile
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.live import voiceprint_events
from app.tasks.privacy.privacy_purge_task import privacy_purge_task
from tests.fixtures.speaker_cleanup_seams import make_speaker

WITHDRAW = {"confirm": "WITHDRAW"}


@pytest.fixture
def queued(monkeypatch) -> list[dict[str, Any]]:
    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        privacy_purge_task,
        "apply_async",
        lambda args=None, kwargs=None, **o: sent.append(kwargs or {}),
    )
    monkeypatch.setattr(voiceprint_events, "publish_scope_changed", lambda **kw: True)
    return sent


@pytest.fixture
def profile(gov) -> SpeakerProfile:
    row = SpeakerProfile(
        uuid=uuid.uuid4(), user_id=gov.alice.id, organization_id=gov.org.id, name="Alice's contact"
    )
    gov.db.add(row)
    gov.db.commit()
    return row


def _url(profile: SpeakerProfile, tail: str) -> str:
    return f"/api/privacy/profiles/{profile.uuid}/{tail}"


def _records(db, profile) -> list[VoiceprintConsentRecord]:
    db.expire_all()
    return list(
        db.query(VoiceprintConsentRecord)
        .filter(VoiceprintConsentRecord.speaker_profile_id == profile.id)
        .order_by(VoiceprintConsentRecord.id)
        .all()
    )


def test_the_owner_withdraws_and_a_profile_purge_is_queued(gov, client, profile, queued):
    speaker = make_speaker(gov.db, gov.alice, gov.file(gov.alice), name="SPEAKER_00")
    speaker.profile_id = profile.id
    gov.db.commit()

    with gov.acting_as(gov.alice):
        response = client.post(_url(profile, "withdraw-consent"), json=WITHDRAW)

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    body = response.json()
    gov.db.refresh(profile)
    (record,) = _records(gov.db, profile)
    assert str(record.uuid) == body["consent_record_uuid"]
    assert (record.action, record.method, record.subject_kind) == (
        "withdraw",
        "subject_self",
        "profile",
    )
    assert record.notice_key is None and record.recorded_by_user_id == gov.alice.id
    assert (profile.consent_state, profile.consent_record_id) == ("withdrawn", record.id)

    (call,) = queued
    assert call["purge_reason"] == "withdrawal" and call["targets"] == ["voiceprints"]
    assert call["scope"]["kind"] == "profile"
    assert call["scope"]["profile_uuids"] == [str(profile.uuid)]
    assert call["scope"]["speaker_ids"] == [speaker.id]  # the snapshot the purge keeps selecting by
    assert call["scope"]["organization_id"] == gov.org.id  # the purge audit event is org-stamped
    task = gov.db.get(Task, body["purge_task_id"])
    assert task is not None and task.task_type == "privacy_purge"
    assert task.user_id == gov.alice.id


def test_the_profile_row_name_and_links_stay(gov, client, profile, queued):
    speaker = make_speaker(gov.db, gov.alice, gov.file(gov.alice), name="SPEAKER_00")
    speaker.profile_id = profile.id
    speaker.display_name = "Alice's contact"
    speaker.identity_source = "human"
    gov.db.commit()

    with gov.acting_as(gov.alice):
        client.post(_url(profile, "withdraw-consent"), json=WITHDRAW)

    gov.db.expire_all()
    assert gov.db.get(SpeakerProfile, profile.id).name == "Alice's contact"
    assert gov.db.get(type(speaker), speaker.id).profile_id == profile.id


def test_an_org_admin_withdraws_for_a_member_and_it_is_recorded_as_admin_recorded(
    gov, client, profile, queued
):
    with gov.acting_as(gov.admin):
        response = client.post(_url(profile, "withdraw-consent"), json=WITHDRAW)

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    (record,) = _records(gov.db, profile)
    assert (record.method, record.recorded_by_user_id) == ("admin_recorded", gov.admin.id)


@pytest.mark.parametrize("tail", ["withdraw-consent", "restriction"])
def test_anyone_else_gets_a_404_exactly_like_a_missing_profile(gov, client, profile, queued, tail):
    send = client.post if tail == "withdraw-consent" else client.put
    body = WITHDRAW if tail == "withdraw-consent" else {"restricted": True}

    with gov.acting_as(gov.bob):  # same organization, not the owner, not an admin
        same_org = send(_url(profile, tail), json=body)
    with gov.acting_as(gov.outsider, org=None):
        stranger = send(_url(profile, tail), json=body)
    with gov.acting_as(gov.alice):
        missing = send(f"/api/privacy/profiles/{uuid.uuid4()}/{tail}", json=body)

    assert same_org.status_code == stranger.status_code == missing.status_code == 404
    assert same_org.json() == stranger.json() == missing.json()
    assert queued == [] and _records(gov.db, profile) == []
    gov.db.refresh(profile)
    assert (profile.consent_state, profile.restricted_at) == ("unspecified", None)


def test_the_confirmation_word_is_required(gov, client, profile, queued):
    with gov.acting_as(gov.alice):
        for body in ({}, {"confirm": "withdraw"}, {"confirm": "PURGE"}):
            assert client.post(_url(profile, "withdraw-consent"), json=body).status_code == 422
    assert queued == [] and _records(gov.db, profile) == []


def test_a_purge_that_cannot_be_queued_still_withdraws_and_a_repeat_queues_it(
    gov, client, profile, monkeypatch, queued
):
    def refuse(args=None, kwargs=None, **options):
        raise OSError("broker down")

    monkeypatch.setattr(privacy_purge_task, "apply_async", refuse)
    with gov.acting_as(gov.alice):
        down = client.post(_url(profile, "withdraw-consent"), json=WITHDRAW)
    assert down.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    gov.db.refresh(profile)
    assert profile.consent_state == "withdrawn" and len(_records(gov.db, profile)) == 1

    monkeypatch.setattr(
        privacy_purge_task, "apply_async", lambda args=None, kwargs=None, **o: queued.append(kwargs)
    )
    with gov.acting_as(gov.alice):
        again = client.post(_url(profile, "withdraw-consent"), json=WITHDRAW)
    assert again.status_code == status.HTTP_202_ACCEPTED
    assert len(queued) == 1
    # The repeat re-queued the purge and wrote no second record: one withdrawal, one record.
    assert len(_records(gov.db, profile)) == 1
    assert again.json()["consent_record_uuid"] == str(_records(gov.db, profile)[0].uuid)


def test_the_withdrawal_is_audited_without_a_name(gov, client, profile, queued, monkeypatch):
    from app.services.audit import audit_outbox

    staged: list[dict[str, Any]] = []
    real = audit_outbox.stage

    def spy(db, **kwargs):
        staged.append(kwargs)
        return real(db, **kwargs)

    monkeypatch.setattr(audit_outbox, "stage", spy)
    with gov.acting_as(gov.alice):
        client.post(_url(profile, "withdraw-consent"), json=WITHDRAW)

    (event,) = [e for e in staged if e["event_type"].value == "privacy.consent.withdraw"]
    assert event["organization_id"] == gov.org.id
    assert event["resource_uuid"] == str(profile.uuid)
    assert "Alice" not in repr(event)


def test_the_withdrawal_records_the_voiceprint_purge_it_requested(
    gov, client, profile, queued, monkeypatch
):
    """The purge a withdrawal queues is on the audit trail from the request on: one
    AuditEventType.PRIVACY_VOICEPRINT_PURGE, phase ``requested``, org-stamped, by the owner."""
    from app.auth.audit_events import AuditEventType
    from app.services.privacy import purge_report

    logged: list[dict[str, Any]] = []
    monkeypatch.setattr(purge_report.audit_logger, "log", lambda **kw: logged.append(kw))
    with gov.acting_as(gov.alice):
        response = client.post(
            f"/api/privacy/profiles/{profile.uuid}/withdraw-consent", json=WITHDRAW
        )

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    (event,) = [e for e in logged if e["event_type"] == AuditEventType.PRIVACY_VOICEPRINT_PURGE]
    assert event["details"]["phase"] == "requested"
    assert event["details"]["purge_reason"] == "withdrawal"
    assert event["details"]["purge_scope"]["profile_uuids"] == [str(profile.uuid)]
    assert event["organization_id"] == gov.org.id
    assert event["user_id"] == gov.alice.id


def test_restriction_sets_keeps_and_lifts_the_time(gov, client, profile, queued):
    url = _url(profile, "restriction")
    with gov.acting_as(gov.alice):
        first = client.put(url, json={"restricted": True}).json()
        again = client.put(url, json={"restricted": True}).json()
        lifted = client.put(url, json={"restricted": False}).json()

    assert first["restricted"] is True and first["restricted_at"] is not None
    assert again == first  # a repeat keeps the original time
    assert lifted == {"restricted": False, "restricted_at": None}
    gov.db.refresh(profile)
    assert profile.restricted_at is None
    assert queued == []  # restricting never deletes anything


def test_restriction_by_the_org_admin_works(gov, client, profile, queued):
    with gov.acting_as(gov.admin):
        response = client.put(_url(profile, "restriction"), json={"restricted": True})
    assert response.status_code == 200 and response.json()["restricted"] is True

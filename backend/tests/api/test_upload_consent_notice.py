"""A recording's consent names the notice the uploader saw (issue #1132, lane L3).

``POST /files/prepare`` and ``PATCH /files/{uuid}/voiceprint-consent`` take the notice (key,
version, sha256 of the text served) with a ``granted`` state; while upload consent is required it
is mandatory, a stale one is a 409, and every consent change writes one append-only record in the
same transaction. The default settings stay as they were: no notice is needed, and the record is
written against the notice in force.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import status

import app.core.constants.privacy as privacy_constants
from app.core import privacy_defaults as d
from app.models.media import MediaFile
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.privacy import notices
from app.services.privacy.policy import clear_write_backstop_cache
from tests.fixtures.privacy_switches import upsert_system_setting

pytestmark = pytest.mark.xdist_group("privacy_system_settings")

KEY = d.NOTICE_UPLOAD_STATEMENT


@pytest.fixture(autouse=True)
def _fresh_backstop():
    clear_write_backstop_cache()
    yield
    clear_write_backstop_cache()


def _ref(db, key: str = KEY, **override: str) -> dict[str, str]:
    notice = notices.effective_notice(db, key)
    return {"key": key, "version": notice.version, "sha256": notice.sha256} | override


def _prepare(actor, **extra: Any):
    payload = {"filename": "c.wav", "file_size": 4096, "content_type": "audio/wav", **extra}
    return actor.post("/api/files/prepare", json=payload)


def _records(db, file_uuid: str) -> list[VoiceprintConsentRecord]:
    db.expire_all()
    file_id = db.query(MediaFile.id).filter(MediaFile.uuid == uuid.UUID(file_uuid)).scalar()
    return list(
        db.query(VoiceprintConsentRecord)
        .filter(VoiceprintConsentRecord.media_file_id == file_id)
        .order_by(VoiceprintConsentRecord.id)
        .all()
    )


def _require(db, on: bool) -> None:
    upsert_system_setting(
        db,
        privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY,
        "true" if on else "false",
    )


def test_by_default_a_grant_needs_no_notice_and_is_recorded_against_the_notice_in_force(as_owner):
    response = _prepare(as_owner, voiceprint_consent="granted")

    assert response.status_code == status.HTTP_200_OK
    (record,) = _records(as_owner.db, response.json()["file_id"])
    current = notices.effective_notice(as_owner.db, KEY)
    assert (record.action, record.purpose, record.method) == (
        "grant",
        "voiceprint_create",
        "uploader_statement",
    )
    assert (record.notice_key, record.notice_version, record.notice_sha256) == (
        KEY,
        current.version,
        current.sha256,
    )
    assert record.lawful_basis == "consent"
    assert record.recorded_by_user_id == as_owner.user.id


def test_a_file_with_no_stated_consent_writes_no_record(as_owner):
    body = _prepare(as_owner).json()

    assert _records(as_owner.db, body["file_id"]) == []


def test_required_consent_with_the_current_notice_records_exactly_that_text(as_owner):
    _require(as_owner.db, True)
    ref = _ref(as_owner.db)

    response = _prepare(as_owner, voiceprint_consent="granted", voiceprint_consent_notice=ref)

    assert response.status_code == status.HTTP_200_OK
    (record,) = _records(as_owner.db, response.json()["file_id"])
    assert (record.notice_key, record.notice_version, record.notice_sha256) == (
        ref["key"],
        ref["version"],
        ref["sha256"],
    )


def test_required_consent_without_a_notice_is_refused_and_creates_no_file(as_owner):
    _require(as_owner.db, True)
    before = as_owner.db.query(MediaFile).count()

    response = _prepare(as_owner, voiceprint_consent="granted")

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {"code": "consent_notice_required"}
    as_owner.db.expire_all()
    assert as_owner.db.query(MediaFile).count() == before


@pytest.mark.parametrize(
    "stale",
    [{"version": "0-old"}, {"sha256": "0" * 64}, {"key": d.NOTICE_US_BIOMETRIC_RELEASE}],
)
def test_a_stale_or_wrong_notice_is_a_409_and_creates_no_file(as_owner, stale):
    _require(as_owner.db, True)
    before = as_owner.db.query(MediaFile).count()

    response = _prepare(
        as_owner, voiceprint_consent="granted", voiceprint_consent_notice=_ref(as_owner.db, **stale)
    )

    assert response.status_code == status.HTTP_409_CONFLICT
    assert response.json()["detail"] == {"code": "consent_notice_outdated"}
    as_owner.db.expire_all()
    assert as_owner.db.query(MediaFile).count() == before


def test_a_form_left_open_across_an_override_is_refused(as_owner):
    ref = _ref(as_owner.db)
    notices.set_override(as_owner.db, KEY, "acme-2", "New words.")

    response = _prepare(as_owner, voiceprint_consent="granted", voiceprint_consent_notice=ref)

    assert response.status_code == status.HTTP_409_CONFLICT


def test_a_decline_is_recorded_and_needs_no_notice_even_when_consent_is_required(as_owner):
    _require(as_owner.db, True)

    response = _prepare(as_owner, voiceprint_consent="declined")

    assert response.status_code == status.HTTP_200_OK
    (record,) = _records(as_owner.db, response.json()["file_id"])
    assert record.action == "decline"


def test_the_owner_changing_the_state_later_adds_one_record_per_change(as_owner, monkeypatch):
    from app.tasks.privacy.privacy_purge_task import privacy_purge_task

    monkeypatch.setattr(privacy_purge_task, "apply_async", lambda *a, **k: None)
    file_uuid = _prepare(as_owner, voiceprint_consent="granted").json()["file_id"]
    url = f"/api/files/{file_uuid}/voiceprint-consent"

    declined = as_owner.patch(url, json={"state": "declined"})
    repeated = as_owner.patch(url, json={"state": "declined"})
    regranted = as_owner.patch(url, json={"state": "granted"})

    assert [r.action for r in _records(as_owner.db, file_uuid)] == ["grant", "decline", "grant"]
    assert declined.json()["consent_record_uuid"] is not None
    assert repeated.json()["consent_record_uuid"] is None  # nothing changed, nothing recorded
    records = _records(as_owner.db, file_uuid)
    assert regranted.json()["consent_record_uuid"] == str(records[-1].uuid)


def test_patch_to_granted_under_required_consent_checks_the_notice(as_owner):
    file_uuid = _prepare(as_owner).json()["file_id"]
    _require(as_owner.db, True)
    url = f"/api/files/{file_uuid}/voiceprint-consent"

    missing = as_owner.patch(url, json={"state": "granted"})
    stale = as_owner.patch(url, json={"state": "granted", "notice": _ref(as_owner.db, version="x")})
    good = as_owner.patch(url, json={"state": "granted", "notice": _ref(as_owner.db)})

    assert missing.status_code == status.HTTP_409_CONFLICT
    assert missing.json()["detail"] == {"code": "consent_notice_required"}
    assert stale.status_code == status.HTTP_409_CONFLICT
    assert stale.json()["detail"] == {"code": "consent_notice_outdated"}
    assert good.status_code == status.HTTP_200_OK
    assert [r.action for r in _records(as_owner.db, file_uuid)] == ["grant"]


def test_complete_only_restricts_so_it_records_a_decline_and_never_a_grant(as_owner):
    from app.services.privacy import file_consent

    file_uuid = _prepare(as_owner, voiceprint_consent="granted").json()["file_id"]
    row = as_owner.db.query(MediaFile).filter(MediaFile.uuid == uuid.UUID(file_uuid)).one()

    assert file_consent.restrict_at_complete(as_owner.db, row, "granted", as_owner.user.id) is False
    assert file_consent.restrict_at_complete(as_owner.db, row, "declined", as_owner.user.id) is True
    as_owner.db.flush()

    assert [r.action for r in _records(as_owner.db, file_uuid)] == ["grant", "decline"]

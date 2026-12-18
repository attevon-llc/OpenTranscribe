"""The consent record writer: who may record what, and what each change leaves behind (#1132, L3).

A record is evidence, so the rules around it are what is tested: a method an actor may not use is
refused before anything is written, a written release carries its reference, a restricted profile
is not granted, withdrawal leaves a notice-less record and flips the gate, and the live scope is
told to refresh only after a change.
"""

from __future__ import annotations

import uuid
from datetime import UTC
from datetime import datetime

import pytest

from app.core import privacy_defaults as d
from app.models.speaker import SpeakerProfile
from app.models.voiceprint_consent_record import VoiceprintConsentRecord
from app.services.privacy import consent_record_queries as queries
from app.services.privacy import consent_service as service
from app.services.privacy import notices
from app.services.privacy import policy
from app.services.privacy.notices import NoticeRef
from tests.fixtures.privacy_switches import upsert_system_setting
from tests.fixtures.speaker_cleanup_seams import make_file

pytestmark = [pytest.mark.unit, pytest.mark.xdist_group("privacy_system_settings")]

KEY = d.NOTICE_UPLOAD_STATEMENT


def _profile(db, user, **kw) -> SpeakerProfile:
    profile = SpeakerProfile(
        uuid=uuid.uuid4(), user_id=user.id, name=f"P-{uuid.uuid4().hex[:6]}", **kw
    )
    db.add(profile)
    db.flush()
    return profile


def _ref(db) -> NoticeRef:
    n = notices.effective_notice(db, KEY)
    return NoticeRef(n.key, n.version, n.sha256)


def _grant(db, profile, user, **over):
    args = {
        "purpose": "cross_recording_identification",
        "method": "subject_self",
        "notice_ref": _ref(db),
        "lawful_basis": None,
        "evidence_reference": None,
        "actor_user_id": user.id,
        "actor_is_admin": False,
    }
    return service.grant_profile_consent(db, profile, **(args | over))


def _records(db, profile) -> list[VoiceprintConsentRecord]:
    return list(
        db.query(VoiceprintConsentRecord)
        .filter(VoiceprintConsentRecord.speaker_profile_id == profile.id)
        .order_by(VoiceprintConsentRecord.id)
        .all()
    )


def test_a_grant_sets_the_state_and_points_the_profile_at_its_record(db_session, normal_user):
    profile = _profile(db_session, normal_user)

    result = _grant(db_session, profile, normal_user)

    assert result.state_changed is True
    assert (profile.consent_state, profile.consent_record_id) == ("granted", result.record.id)
    assert _records(db_session, profile) == [result.record]


def test_the_lawful_basis_follows_the_instance_setting_unless_the_caller_names_one(
    db_session, normal_user
):
    upsert_system_setting(db_session, d.PRIVACY_VOICEPRINT_LAWFUL_BASIS_KEY, "explicit_consent")
    profile = _profile(db_session, normal_user)

    assert _grant(db_session, profile, normal_user).record.lawful_basis == "explicit_consent"
    assert (
        _grant(db_session, profile, normal_user, lawful_basis="employment").record.lawful_basis
        == "employment"
    )


def test_a_non_administrator_cannot_record_an_admin_recorded_consent(db_session, normal_user):
    profile = _profile(db_session, normal_user)

    with pytest.raises(service.ConsentMethodError):
        _grant(db_session, profile, normal_user, method="admin_recorded")
    assert _grant(db_session, profile, normal_user, method="admin_recorded", actor_is_admin=True)


@pytest.mark.parametrize("reference", [None, "", "   "])
def test_a_written_release_without_a_reference_is_refused_and_writes_nothing(
    db_session, normal_user, reference
):
    profile = _profile(db_session, normal_user)

    with pytest.raises(service.ConsentMethodError):
        _grant(
            db_session,
            profile,
            normal_user,
            method="written_release_on_file",
            evidence_reference=reference,
        )
    assert _records(db_session, profile) == []
    assert profile.consent_state == "unspecified"


def test_a_stale_notice_writes_nothing(db_session, normal_user):
    profile = _profile(db_session, normal_user)
    stale = NoticeRef(KEY, "0-old", "0" * 64)

    with pytest.raises(notices.NoticeOutdatedError):
        _grant(db_session, profile, normal_user, notice_ref=stale)
    assert _records(db_session, profile) == []


def test_a_restricted_profile_cannot_be_granted(db_session, normal_user):
    profile = _profile(db_session, normal_user, restricted_at=datetime.now(UTC))

    with pytest.raises(service.ProfileRestrictedError):
        _grant(db_session, profile, normal_user)
    assert _records(db_session, profile) == []


def test_a_sharing_grant_is_a_record_only(db_session, normal_user):
    profile = _profile(db_session, normal_user)

    result = _grant(db_session, profile, normal_user, purpose="profile_sharing")

    assert result.state_changed is False
    assert (profile.consent_state, profile.consent_record_id) == ("unspecified", None)


def test_the_whole_lifecycle_flips_the_gate_each_way(db_session, normal_user):
    """unspecified -> granted -> withdrawn -> granted again, with the setting on."""
    upsert_system_setting(db_session, d.PRIVACY_PROFILE_CONSENT_REQUIRED_KEY, "true")
    profile = _profile(db_session, normal_user)

    def allowed() -> bool:
        return policy.assert_profile_embedding_allowed(profile.id, db=db_session)

    assert allowed() is False  # unspecified
    _grant(db_session, profile, normal_user)
    assert allowed() is True
    # What the profile lifecycle's withdraw leaves behind (its own test covers record and purge).
    queries.set_profile_consent(db_session, profile.id, "withdrawn", None)
    profile.consent_state = "withdrawn"
    assert allowed() is False
    _grant(db_session, profile, normal_user)
    assert allowed() is True
    assert [r.action for r in _records(db_session, profile)] == ["grant", "grant"]


def test_a_file_decline_names_the_notice_on_offer_and_a_grant_the_notice_shown(
    db_session, normal_user
):
    media_file = make_file(db_session, normal_user)
    shown = notices.effective_notice(db_session, KEY)

    declined = service.record_file_consent(
        db_session, media_file, "declined", notice=None, actor_user_id=normal_user.id
    )
    granted = service.record_file_consent(
        db_session, media_file, "granted", notice=shown, actor_user_id=normal_user.id
    )

    assert (declined.action, granted.action) == ("decline", "grant")
    assert declined.notice_sha256 == granted.notice_sha256 == shown.sha256
    assert declined.subject_uuid == media_file.uuid
    with pytest.raises(ValueError, match="granted or declined"):
        service.record_file_consent(
            db_session, media_file, "unspecified", notice=None, actor_user_id=normal_user.id
        )


def test_the_file_grant_check_demands_a_notice_only_while_upload_consent_is_required(db_session):
    import app.core.constants.privacy as privacy_constants

    assert service.notice_for_file_grant(db_session, None) is None
    upsert_system_setting(
        db_session, privacy_constants.PRIVACY_VOICEPRINT_UPLOAD_CONSENT_REQUIRED_KEY, "true"
    )
    with pytest.raises(service.ConsentNoticeRequiredError):
        service.notice_for_file_grant(db_session, None)
    current = notices.effective_notice(db_session, KEY)
    assert service.notice_for_file_grant(db_session, _ref(db_session)) == current


def test_the_live_scope_is_told_to_refresh_with_the_owner_and_organization(
    db_session, normal_user, monkeypatch
):
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.services.live.voiceprint_events.publish_scope_changed", lambda **kw: sent.append(kw)
    )
    profile = _profile(db_session, normal_user)

    service.publish_scope_changed(db_session, profile)

    assert sent == [{"user_uuid": str(normal_user.uuid), "org_uuid": None}]

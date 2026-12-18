"""``/api/speaker-reviews`` over HTTP: who sees a review, what they may answer, what it writes.

Real Postgres (``scripts/test/run-backend-tests.sh --throwaway-db``); the OpenSearch seams the speaker
cleanup reaches are recorders (``speaker_os_seams``), so an answer runs the real identity and
cleanup services end to end. The v0.8.0 speaker-embedding cutover design notes.
"""

from __future__ import annotations

import uuid as uuid_pkg
from typing import Any

import pytest
from sqlalchemy import func

import app.core.constants.privacy as privacy_constants
from app.auth.audit import audit_logger
from app.auth.audit_events import AuditEventType
from app.models.organization import Organization
from app.models.organization import OrganizationMembership
from app.models.prompt import UserSetting
from app.models.speaker import SpeakerProfileBlacklist
from app.models.speaker_identity_event import SpeakerIdentityEvent
from app.models.voiceprint_upgrade import SpeakerIdentityReview
from app.services.speakers.speaker_identity_rules import record_unassignment
from tests.fixtures.speaker_cleanup_seams import make_file
from tests.fixtures.speaker_cleanup_seams import make_profile
from tests.fixtures.speaker_cleanup_seams import make_speaker

pytestmark = pytest.mark.usefixtures("speaker_os_seams")

LIST = "/api/speaker-reviews"


def _resolve_url(review: SpeakerIdentityReview | str) -> str:
    key = review if isinstance(review, str) else review.uuid
    return f"{LIST}/{key}/resolve"


def _seed(
    db,
    owner,
    *,
    reason: str = "rematch_disagrees",
    linked: bool = True,
    candidate: bool = True,
    confidence: float | None = 0.82,
    org: Organization | None = None,
    source: str | None = "voiceprint",
) -> dict[str, Any]:
    """A file of ``owner`` with one speaker, optionally linked to "Alice", and its open review."""
    media = make_file(db, owner)
    media.organization_id = org.id if org else None
    current = make_profile(db, owner, f"Alice-{uuid_pkg.uuid4().hex[:6]}") if linked else None
    proposed = make_profile(db, owner, f"Bob-{uuid_pkg.uuid4().hex[:6]}") if candidate else None
    for profile in (current, proposed):
        if profile is not None:
            profile.organization_id = org.id if org else None
    speaker = make_speaker(
        db,
        owner,
        media,
        display_name=current.name if current else None,
        profile_id=current.id if current else None,
        identity_source=source if current else None,
        verified=bool(current),
    )
    review = SpeakerIdentityReview(
        speaker_id=speaker.id,
        media_file_id=media.id,
        owner_user_id=owner.id,
        organization_id=org.id if org else None,
        reason=reason,
        current_profile_id=current.id if current else None,
        candidate_profile_id=proposed.id if proposed else None,
        confidence=confidence,
    )
    db.add(review)
    db.commit()
    return {
        "file": media,
        "speaker": speaker,
        "current": current,
        "candidate": proposed,
        "review": review,
    }


def _events(db, speaker) -> int:
    return int(
        db.query(func.count(SpeakerIdentityEvent.id))
        .filter(SpeakerIdentityEvent.speaker_id == speaker.id)
        .scalar()
    )


def _org(db) -> Organization:
    row = Organization(
        external_org_id=f"org_vpu_{uuid_pkg.uuid4().hex[:10]}", name="vpu org", is_active=True
    )
    db.add(row)
    db.commit()
    return row


@pytest.fixture
def tenants(monkeypatch):
    """Per-user org resolution: ``tenants[user_id] = (org_id, role)``; anyone else is personal."""
    table: dict[int, tuple[int, str]] = {}

    def _resolve(_request, _db, user):
        return table.get(int(user.id), (None, None))

    monkeypatch.setattr("app.api.deps_context.resolve_org_context", _resolve)
    return table


@pytest.fixture
def dispatched(monkeypatch) -> list[dict]:
    sent: list[dict] = []
    monkeypatch.setattr(
        "app.core.celery.celery_app.send_task",
        lambda name, **kw: sent.append({"name": name, **kw}),
    )
    return sent


# --- who sees what ---------------------------------------------------------------------------


def test_the_owner_sees_only_their_own_reviews(
    client, db_session, normal_user, other_user, user_token_headers
):
    mine = _seed(db_session, normal_user)
    _seed(db_session, other_user)
    response = client.get(LIST, headers=user_token_headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert [i["uuid"] for i in body["items"]] == [str(mine["review"].uuid)]
    item = body["items"][0]
    assert item["speaker_uuid"] == str(mine["speaker"].uuid)
    assert item["file_uuid"] == str(mine["file"].uuid)
    assert item["current_profile_name"] == mine["current"].name
    assert item["candidate_profile_name"] == mine["candidate"].name
    assert item["confidence_display"] == "82%"
    assert item["actions"] == ["keep", "accept", "unlink"]
    assert item["preview_url"].endswith(f"/speakers/{mine['speaker'].uuid}/media-preview")
    assert body["next_cursor"] is None


def test_another_users_review_is_the_same_404_as_a_missing_one(
    client, db_session, normal_user, other_user, other_user_auth_headers
):
    theirs = _seed(db_session, normal_user)
    before = _events(db_session, theirs["speaker"])
    seen = client.post(
        _resolve_url(theirs["review"]), json={"action": "keep"}, headers=other_user_auth_headers
    )
    missing = client.post(
        _resolve_url(str(uuid_pkg.uuid4())),
        json={"action": "keep"},
        headers=other_user_auth_headers,
    )
    assert seen.status_code == missing.status_code == 404
    assert seen.json() == missing.json()
    db_session.refresh(theirs["review"])
    assert theirs["review"].resolved_at is None
    assert _events(db_session, theirs["speaker"]) == before


def test_an_org_admin_sees_and_answers_the_orgs_reviews_and_an_outsider_cannot(
    client,
    db_session,
    normal_user,
    other_user,
    admin_user,
    user_token_headers,
    other_user_auth_headers,
    admin_token_headers,
    tenants,
):
    org = _org(db_session)
    for user, role in ((normal_user, "org:admin"), (other_user, "org:member")):
        db_session.add(OrganizationMembership(organization_id=org.id, user_id=user.id, role=role))
        tenants[int(user.id)] = (org.id, role)
    db_session.commit()
    members = _seed(db_session, other_user, org=org)
    personal = _seed(db_session, other_user)

    admin_view = client.get(LIST, headers=user_token_headers).json()["items"]
    assert [i["uuid"] for i in admin_view] == [str(members["review"].uuid)]
    # The org admin is not the file's owner: the owner-only preview route is not offered.
    assert admin_view[0]["preview_url"] is None
    # The member, in the org tenant, sees the org review but not their personal one.
    member_view = client.get(LIST, headers=other_user_auth_headers).json()["items"]
    assert [i["uuid"] for i in member_view] == [str(members["review"].uuid)]
    # A platform admin outside the organization sees neither and cannot answer.
    assert client.get(LIST, headers=admin_token_headers).json()["items"] == []
    refused = client.post(
        _resolve_url(members["review"]), json={"action": "keep"}, headers=admin_token_headers
    )
    assert refused.status_code == 404
    refused_personal = client.post(
        _resolve_url(personal["review"]), json={"action": "keep"}, headers=user_token_headers
    )
    assert refused_personal.status_code == 404, "an org admin never reaches a personal review"

    answered = client.post(
        _resolve_url(members["review"]), json={"action": "keep"}, headers=user_token_headers
    )
    assert answered.status_code == 200, answered.text
    assert answered.json()["resolution"] == "kept"


def test_cursor_paging_returns_every_review_once(
    client, db_session, normal_user, user_token_headers
):
    seeded = {str(_seed(db_session, normal_user)["review"].uuid) for _ in range(3)}
    first = client.get(LIST, params={"limit": 2}, headers=user_token_headers).json()
    assert len(first["items"]) == 2 and first["next_cursor"]
    rest = client.get(
        LIST, params={"limit": 2, "cursor": first["next_cursor"]}, headers=user_token_headers
    ).json()
    got = [i["uuid"] for i in first["items"] + rest["items"]]
    assert sorted(got) == sorted(seeded) and len(got) == len(set(got))
    bad = client.get(LIST, params={"cursor": "not-a-uuid"}, headers=user_token_headers)
    assert bad.status_code == 400


# --- privacy ---------------------------------------------------------------------------------


def test_voiceprints_off_hides_the_candidate_the_score_and_the_machine_link(
    client, db_session, normal_user, user_token_headers
):
    seeded = _seed(db_session, normal_user)
    db_session.add(
        UserSetting(
            user_id=normal_user.id,
            setting_key=privacy_constants.PRIVACY_USER_VOICEPRINT_MATCHING_KEY,
            setting_value="false",
        )
    )
    db_session.commit()
    response = client.get(LIST, headers=user_token_headers)
    assert response.status_code == 200
    item = response.json()["items"][0]
    assert item["candidate_profile_name"] is None and item["candidate_profile_uuid"] is None
    assert item["confidence"] is None and item["confidence_display"] is None
    assert item["current_profile_name"] is None, "a voiceprint-made link is hidden while off"
    assert item["note"] == "voiceprints_off"
    assert item["actions"] == ["keep"]
    for hidden in (seeded["candidate"].name, seeded["current"].name):
        assert hidden not in response.text
    refused = client.post(
        _resolve_url(seeded["review"]), json={"action": "accept"}, headers=user_token_headers
    )
    assert refused.status_code == 400


# --- answers ---------------------------------------------------------------------------------


@pytest.mark.parametrize("action", ["keep", "accept", "unlink"])
def test_each_answer_writes_exactly_one_identity_event(
    client, db_session, normal_user, user_token_headers, action
):
    seeded = _seed(db_session, normal_user)
    before = _events(db_session, seeded["speaker"])
    response = client.post(
        _resolve_url(seeded["review"]), json={"action": action}, headers=user_token_headers
    )
    assert response.status_code == 200, response.text
    assert _events(db_session, seeded["speaker"]) == before + 1
    db_session.refresh(seeded["review"])
    db_session.refresh(seeded["speaker"])
    review, speaker = seeded["review"], seeded["speaker"]
    assert review.resolved_at is not None and review.resolved_by_user_id == normal_user.id
    expected = {"keep": "kept", "accept": "accepted", "unlink": "unlinked"}[action]
    assert review.resolution == expected == response.json()["resolution"]
    if action == "keep":
        assert speaker.identity_source == "human"
        assert speaker.profile_id == seeded["current"].id
        assert speaker.identity_source_detail["origin"] == "voiceprint_upgrade_review"
    elif action == "accept":
        assert speaker.profile_id == seeded["candidate"].id
        assert speaker.identity_source == "human"
    else:
        assert speaker.profile_id is None


def test_keep_refuses_the_candidate_from_then_on(
    client, db_session, normal_user, user_token_headers
):
    seeded = _seed(db_session, normal_user)
    client.post(_resolve_url(seeded["review"]), json={"action": "keep"}, headers=user_token_headers)
    blocked = (
        db_session.query(SpeakerProfileBlacklist)
        .filter_by(speaker_id=seeded["speaker"].id, profile_id=seeded["candidate"].id)
        .count()
    )
    assert blocked == 1


def test_accept_on_a_refused_candidate_is_409_and_changes_nothing(
    client, db_session, normal_user, user_token_headers
):
    seeded = _seed(db_session, normal_user)
    record_unassignment(
        db_session,
        [seeded["speaker"].id],
        against_speaker_ids=[],
        profile_id=seeded["candidate"].id,
    )
    db_session.commit()
    before = _events(db_session, seeded["speaker"])
    response = client.post(
        _resolve_url(seeded["review"]), json={"action": "accept"}, headers=user_token_headers
    )
    assert response.status_code == 409
    assert "not this person" in response.json()["detail"]
    db_session.refresh(seeded["review"])
    db_session.refresh(seeded["speaker"])
    assert seeded["review"].resolved_at is None
    assert seeded["speaker"].profile_id == seeded["current"].id
    assert _events(db_session, seeded["speaker"]) == before


def test_a_second_answer_is_409(client, db_session, normal_user, user_token_headers):
    seeded = _seed(db_session, normal_user)
    url = _resolve_url(seeded["review"])
    assert client.post(url, json={"action": "keep"}, headers=user_token_headers).status_code == 200
    before = _events(db_session, seeded["speaker"])
    again = client.post(url, json={"action": "unlink"}, headers=user_token_headers)
    assert again.status_code == 409
    db_session.refresh(seeded["speaker"])
    assert seeded["speaker"].profile_id == seeded["current"].id
    assert _events(db_session, seeded["speaker"]) == before


def test_a_catchup_proposal_offers_accept_and_keep_dismisses_without_an_identity(
    client, db_session, normal_user, user_token_headers
):
    seeded = _seed(db_session, normal_user, linked=False)
    item = client.get(LIST, headers=user_token_headers).json()["items"][0]
    assert item["note"] == "proposal" and item["actions"] == ["keep", "accept"]
    response = client.post(
        _resolve_url(seeded["review"]), json={"action": "keep"}, headers=user_token_headers
    )
    assert response.status_code == 200
    db_session.refresh(seeded["speaker"])
    assert seeded["speaker"].identity_source is None, "nothing was named, nothing is confirmed"
    assert _events(db_session, seeded["speaker"]) == 0


def test_a_single_window_voice_offers_keep_or_unlink_and_keep_closes_it(
    client, db_session, normal_user, user_token_headers, dispatched
):
    seeded = _seed(db_session, normal_user, reason="low_quality", candidate=False, confidence=None)
    item = client.get(LIST, headers=user_token_headers).json()["items"][0]
    assert item["note"] == "single_window" and item["actions"] == ["keep", "unlink"]
    reembed = client.post(
        _resolve_url(seeded["review"]), json={"action": "reembed"}, headers=user_token_headers
    )
    assert reembed.status_code == 400 and dispatched == []
    keep = client.post(
        _resolve_url(seeded["review"]), json={"action": "keep"}, headers=user_token_headers
    )
    assert keep.json() == {
        "review_uuid": str(seeded["review"].uuid),
        "outcome": "resolved",
        "resolution": "kept",
    }
    assert dispatched == []


def test_a_measured_low_quality_voice_can_be_reembedded_and_stays_open(
    client, db_session, normal_user, user_token_headers, dispatched
):
    seeded = _seed(db_session, normal_user, reason="low_quality", candidate=False, confidence=0.2)
    item = client.get(LIST, headers=user_token_headers).json()["items"][0]
    assert item["actions"] == ["reembed", "keep", "unlink"] and item["note"] is None
    response = client.post(
        _resolve_url(seeded["review"]), json={"action": "reembed"}, headers=user_token_headers
    )
    assert response.json()["outcome"] == "reembed_queued"
    assert dispatched == [
        {
            "name": "voiceprint_upgrade.reembed_speaker",
            "args": [str(seeded["speaker"].uuid), str(seeded["review"].uuid)],
        }
    ]
    db_session.refresh(seeded["review"])
    assert seeded["review"].resolved_at is None


def test_an_answer_on_a_held_file_is_refused_and_audited(
    client, db_session, normal_user, user_token_headers, monkeypatch
):
    seeded = _seed(db_session, normal_user)
    seeded["file"].legal_hold = True
    db_session.commit()
    written: list[dict] = []
    monkeypatch.setattr(audit_logger, "log", lambda **kw: written.append(kw))
    before = _events(db_session, seeded["speaker"])
    response = client.post(
        _resolve_url(seeded["review"]), json={"action": "unlink"}, headers=user_token_headers
    )
    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "FILE_UNDER_LEGAL_HOLD"
    refusals = [e for e in written if e["event_type"] is AuditEventType.CONTENT_HOLD_REFUSED]
    assert [e["details"]["action"] for e in refusals] == ["speaker_link"]
    db_session.refresh(seeded["review"])
    db_session.refresh(seeded["speaker"])
    assert seeded["review"].resolved_at is None
    assert seeded["speaker"].profile_id == seeded["current"].id
    assert _events(db_session, seeded["speaker"]) == before

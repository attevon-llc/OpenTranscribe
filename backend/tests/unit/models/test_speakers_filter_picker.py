"""``GET /speakers?for_filter=true`` — the type-to-search picker roster.

Covers the fix to ``_get_unique_speakers_for_filter`` (quarantine exclusion,
which it previously did not apply) and the new server-side ``q``/``limit``/
``profile_id``/``is_profile`` parameters. Rows are created directly against
the DB session the test client shares (`conftest.py`'s ``get_db`` override),
so none of this needs S3/MinIO — unlike ``tests/api/endpoints/test_speakers.py``,
which uploads real media files and is skipped without it.

Permission matrix row T4 lives here: LEAK (the picker excludes both unshared
AND quarantined speakers) and SHARED (the picker lists the owner's speakers
for a genuinely shared file) — asserted against real share rows.
"""

from __future__ import annotations

import uuid as uuid_pkg

import pytest
from fixtures.media_rows import add_collection_share
from fixtures.media_rows import add_speaker_row
from fixtures.media_rows import add_titled_video

pytestmark = pytest.mark.unit


def _names(response_json) -> set[str]:
    return {row["display_name"] for row in response_json}


def test_t4_leak_the_picker_excludes_an_unshared_speaker(
    client, db_session, normal_user, other_user, user_token_headers
):
    unshared = add_titled_video(db_session, other_user, title="Not shared")
    add_speaker_row(db_session, unshared, other_user, display_name="Priya Patel")

    response = client.get("/api/speakers", params={"for_filter": True}, headers=user_token_headers)
    assert response.status_code == 200
    assert "Priya Patel" not in _names(response.json())


def test_t4_leak_the_picker_excludes_a_quarantined_speaker(
    client, db_session, normal_user, user_token_headers
):
    quarantined = add_titled_video(db_session, normal_user, title="Quarantined", quarantined=True)
    add_speaker_row(db_session, quarantined, normal_user, display_name="Quinn Zhao")

    response = client.get("/api/speakers", params={"for_filter": True}, headers=user_token_headers)
    assert response.status_code == 200
    assert "Quinn Zhao" not in _names(response.json())


def test_t4_shared_the_picker_lists_the_owners_speakers_for_a_shared_file(
    client, db_session, normal_user, other_user, user_token_headers
):
    shared = add_titled_video(db_session, other_user, title="Shared with me")
    add_speaker_row(db_session, shared, other_user, display_name="Priya Patel")
    add_collection_share(db_session, other_user, shared, normal_user)

    response = client.get("/api/speakers", params={"for_filter": True}, headers=user_token_headers)
    assert response.status_code == 200
    row = next(r for r in response.json() if r["display_name"] == "Priya Patel")
    assert row["media_count"] == 1


def test_q_narrows_to_a_substring_case_insensitively(
    client, db_session, normal_user, user_token_headers
):
    media = add_titled_video(db_session, normal_user)
    add_speaker_row(db_session, media, normal_user, display_name="Priya Patel", name="SPEAKER_00")
    add_speaker_row(db_session, media, normal_user, display_name="Quinn Zhao", name="SPEAKER_01")

    response = client.get(
        "/api/speakers", params={"for_filter": True, "q": "priy"}, headers=user_token_headers
    )
    assert response.status_code == 200
    assert _names(response.json()) == {"Priya Patel"}


def test_limit_bounds_the_page_size(client, db_session, normal_user, user_token_headers):
    media = add_titled_video(db_session, normal_user)
    for i in range(5):
        add_speaker_row(
            db_session, media, normal_user, display_name=f"Speaker {i}", name=f"SPEAKER_{i:02d}"
        )

    response = client.get(
        "/api/speakers", params={"for_filter": True, "limit": 2}, headers=user_token_headers
    )
    assert response.status_code == 200
    assert len(response.json()) == 2


def test_is_profile_true_restricts_to_profile_linked_speakers(
    client, db_session, normal_user, user_token_headers
):
    from app.models.speaker import SpeakerProfile

    profile = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=normal_user.id, name="Priya")
    db_session.add(profile)
    db_session.commit()
    db_session.refresh(profile)

    media = add_titled_video(db_session, normal_user)
    add_speaker_row(
        db_session,
        media,
        normal_user,
        display_name="Priya Patel",
        name="SPEAKER_00",
        profile_id=profile.id,
    )
    add_speaker_row(db_session, media, normal_user, display_name="Quinn Zhao", name="SPEAKER_01")

    response = client.get(
        "/api/speakers",
        params={"for_filter": True, "is_profile": True},
        headers=user_token_headers,
    )
    assert response.status_code == 200
    assert _names(response.json()) == {"Priya Patel"}


def test_is_profile_false_restricts_to_unlinked_speakers(
    client, db_session, normal_user, user_token_headers
):
    from app.models.speaker import SpeakerProfile

    profile = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=normal_user.id, name="Priya")
    db_session.add(profile)
    db_session.commit()
    db_session.refresh(profile)

    media = add_titled_video(db_session, normal_user)
    add_speaker_row(
        db_session,
        media,
        normal_user,
        display_name="Priya Patel",
        name="SPEAKER_00",
        profile_id=profile.id,
    )
    add_speaker_row(db_session, media, normal_user, display_name="Quinn Zhao", name="SPEAKER_01")

    response = client.get(
        "/api/speakers",
        params={"for_filter": True, "is_profile": False},
        headers=user_token_headers,
    )
    assert response.status_code == 200
    assert _names(response.json()) == {"Quinn Zhao"}


def test_profile_id_filters_to_a_specific_profile(
    client, db_session, normal_user, user_token_headers
):
    from app.models.speaker import SpeakerProfile

    wanted = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=normal_user.id, name="Priya")
    other = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=normal_user.id, name="Quinn")
    db_session.add_all([wanted, other])
    db_session.commit()
    db_session.refresh(wanted)
    db_session.refresh(other)

    media = add_titled_video(db_session, normal_user)
    add_speaker_row(
        db_session,
        media,
        normal_user,
        display_name="Priya Patel",
        name="SPEAKER_00",
        profile_id=wanted.id,
    )
    add_speaker_row(
        db_session,
        media,
        normal_user,
        display_name="Quinn Zhao",
        name="SPEAKER_01",
        profile_id=other.id,
    )

    response = client.get(
        "/api/speakers",
        params={"for_filter": True, "profile_id": str(wanted.uuid)},
        headers=user_token_headers,
    )
    assert response.status_code == 200
    assert _names(response.json()) == {"Priya Patel"}


def test_profile_id_belonging_to_another_user_resolves_to_empty(
    client, db_session, normal_user, other_user, user_token_headers
):
    from app.models.speaker import SpeakerProfile

    someone_elses = SpeakerProfile(uuid=uuid_pkg.uuid4(), user_id=other_user.id, name="Not yours")
    db_session.add(someone_elses)
    db_session.commit()
    db_session.refresh(someone_elses)

    media = add_titled_video(db_session, normal_user)
    add_speaker_row(db_session, media, normal_user, display_name="Priya Patel", name="SPEAKER_00")

    response = client.get(
        "/api/speakers",
        params={"for_filter": True, "profile_id": str(someone_elses.uuid)},
        headers=user_token_headers,
    )
    assert response.status_code == 200
    assert response.json() == []


def test_t4_leak_the_general_listing_excludes_a_quarantined_speaker(
    client, db_session, normal_user, user_token_headers
):
    """Adversarial-review follow-up: T4's quarantine check was applied only to
    ``_get_unique_speakers_for_filter`` (``for_filter=True``). The GENERAL
    listing (``GET /speakers`` with no ``for_filter``/``file_uuid``) scoped
    only by ``Speaker.user_id == current_user.id`` with no quarantine
    exclusion at all — so a caller's OWN quarantined file's speakers stayed
    fully visible through the default listing, even though the file itself
    404s everywhere else."""
    quarantined = add_titled_video(db_session, normal_user, title="Quarantined", quarantined=True)
    add_speaker_row(db_session, quarantined, normal_user, display_name="Quinn Zhao")
    visible = add_titled_video(db_session, normal_user, title="Visible")
    add_speaker_row(db_session, visible, normal_user, display_name="Priya Patel")

    response = client.get("/api/speakers", headers=user_token_headers)

    assert response.status_code == 200
    names = {row["display_name"] for row in response.json()}
    assert "Quinn Zhao" not in names
    assert "Priya Patel" in names

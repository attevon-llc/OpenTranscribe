"""Characterization tests for ``api/endpoints/speakers/speaker_profiles.py``.

Wave-3 (speakers domain). Pins the CURRENT observable behavior of the speaker
profile + speaker collection endpoints (prefix ``/api/speaker-profiles``):

- ``GET/POST/PUT/DELETE /profiles``                    (profile CRUD)
- ``POST/DELETE /profiles/{uuid}/avatar``              (avatar upload validation)
- ``POST /profiles/{uuid}/confirm-gender``             (gender confirm)

This module was JUST refactored (require_resource_owner adoption, ErrorHandler,
and the 403-unmasking fix in ``list_speaker_profiles``) — these tests
characterize the committed behavior. The 403 ownership contracts are already
pinned in ``test_ownership_contracts.py``; here we add the functional coverage
(happy paths, 401/404/422/400 validation, name-conflict, avatar type/size gates)
on savepoint rows. MinIO is live (no mocking the avatar upload path).

Run: ``venv/bin/pytest tests/api/test_speaker_profiles.py -v -n0``
"""

from __future__ import annotations

import io
import uuid

import pytest
from fastapi import status

from app.core.exceptions import StorageUnavailableError
from app.models.media import MediaFile
from app.models.speaker import Speaker
from app.models.speaker import SpeakerCollection
from app.models.speaker import SpeakerProfile
from tests.fixtures.privacy_purge import assert_profile_delete_accepted
from tests.fixtures.privacy_purge import capture_purges

# These routes now run the shared speaker cleanup (#1214), which reports a store it cannot reach
# as a failure. CI has no OpenSearch, so stand the stores in with the recorders; the live
# behaviour is covered by test_deletion_residue_live.
pytestmark = pytest.mark.usefixtures("speaker_os_seams")

PREFIX = "/api/speaker-profiles"


def _make_profile(db_session, owner, *, name=None) -> SpeakerProfile:
    prof = SpeakerProfile(user_id=owner.id, name=name or f"Profile {uuid.uuid4().hex[:6]}")
    db_session.add(prof)
    db_session.commit()
    db_session.refresh(prof)
    return prof


def _make_collection(db_session, owner, *, name=None) -> SpeakerCollection:
    col = SpeakerCollection(user_id=owner.id, name=name or f"SpkCol {uuid.uuid4().hex[:6]}")
    db_session.add(col)
    db_session.commit()
    db_session.refresh(col)
    return col


def _make_file_and_speaker(db_session, owner):
    mf = MediaFile(
        user_id=owner.id,
        filename="prof.wav",
        storage_path=f"test/{uuid.uuid4().hex}.wav",
        file_size=1024,
        content_type="audio/wav",
        status="completed",
    )
    db_session.add(mf)
    db_session.commit()
    db_session.refresh(mf)
    spk = Speaker(user_id=owner.id, media_file_id=mf.id, name="SPEAKER_00")
    db_session.add(spk)
    db_session.commit()
    db_session.refresh(spk)
    return mf, spk


# ---------------------------------------------------------------------------
# Profile CRUD
# ---------------------------------------------------------------------------


def test_list_profiles_unauthorized(client):
    assert client.get(f"{PREFIX}/profiles").status_code == status.HTTP_401_UNAUTHORIZED


def test_list_profiles_owner_sees_own(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user, name="MyProfile")
    resp = client.get(f"{PREFIX}/profiles", headers=user_token_headers)
    assert resp.status_code == status.HTTP_200_OK
    by_uuid = {p["uuid"]: p for p in resp.json()["items"]}
    assert str(prof.uuid) in by_uuid
    item = by_uuid[str(prof.uuid)]
    assert item["name"] == "MyProfile"
    assert item["is_shared"] is False
    assert item["owner_name"] is None


def test_list_profiles_excludes_other_users_private(
    client, other_user_auth_headers, normal_user, db_session
):
    prof = _make_profile(db_session, normal_user)
    resp = client.get(f"{PREFIX}/profiles", headers=other_user_auth_headers)
    assert resp.status_code == status.HTTP_200_OK
    assert str(prof.uuid) not in {p["uuid"] for p in resp.json()["items"]}


def test_list_profiles_reports_a_presigned_avatar_url(
    client, user_token_headers, normal_user, db_session
):
    """A profile with an avatar gets a presigned URL minted with the 1 h default lifetime."""
    from unittest.mock import patch

    prof = _make_profile(db_session, normal_user, name="WithAvatar")
    prof.avatar_path = f"avatars/{normal_user.id}/{prof.uuid}.png"
    db_session.commit()

    with patch(
        "app.services.storage.minio_service.get_file_url",
        return_value="https://signed.example/a.png",
    ) as mock_url:
        resp = client.get(f"{PREFIX}/profiles", headers=user_token_headers)

    assert resp.status_code == status.HTTP_200_OK
    item = {p["uuid"]: p for p in resp.json()["items"]}[str(prof.uuid)]
    assert item["avatar_url"] == "https://signed.example/a.png"
    mock_url.assert_called_once_with(prof.avatar_path, expires=3600)


def test_list_profiles_survives_an_avatar_url_failure(
    client, user_token_headers, normal_user, db_session
):
    """One unsignable avatar reports a null URL; it must not fail the whole listing."""
    from unittest.mock import patch

    prof = _make_profile(db_session, normal_user, name="BrokenAvatar")
    prof.avatar_path = f"avatars/{normal_user.id}/{prof.uuid}.png"
    db_session.commit()

    with patch(
        "app.services.storage.minio_service.get_file_url",
        side_effect=StorageUnavailableError("minio down"),
    ):
        resp = client.get(f"{PREFIX}/profiles", headers=user_token_headers)

    assert resp.status_code == status.HTTP_200_OK
    item = {p["uuid"]: p for p in resp.json()["items"]}[str(prof.uuid)]
    assert item["avatar_url"] is None


def test_create_profile_200_roundtrip(client, user_token_headers, normal_user, db_session):
    name = f"Created {uuid.uuid4().hex[:6]}"
    resp = client.post(
        f"{PREFIX}/profiles",
        headers=user_token_headers,
        params={"name": name, "description": "desc"},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.json()
    body = resp.json()
    assert body["name"] == name
    assert body["description"] == "desc"
    assert "uuid" in body


def test_create_profile_duplicate_name_400(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user, name="DupeName")
    resp = client.post(f"{PREFIX}/profiles", headers=user_token_headers, params={"name": prof.name})
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["detail"] == "Speaker profile with this name already exists"


def test_create_profile_missing_name_422(client, user_token_headers):
    """``name`` is a required query param → 422 when absent."""
    resp = client.post(f"{PREFIX}/profiles", headers=user_token_headers)
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


def test_update_profile_owner_200(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user)
    resp = client.put(
        f"{PREFIX}/profiles/{prof.uuid}",
        headers=user_token_headers,
        params={"name": "Renamed", "description": "new desc"},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.json()
    assert resp.json()["name"] == "Renamed"
    assert resp.json()["description"] == "new desc"


def test_update_profile_name_conflict_400(client, user_token_headers, normal_user, db_session):
    _make_profile(db_session, normal_user, name="Taken")
    prof = _make_profile(db_session, normal_user, name="Original")
    resp = client.put(
        f"{PREFIX}/profiles/{prof.uuid}",
        headers=user_token_headers,
        params={"name": "Taken"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["detail"] == "Speaker profile with this name already exists"


def test_update_profile_nonexistent_404(client, user_token_headers):
    resp = client.put(
        f"{PREFIX}/profiles/{uuid.uuid4()}",
        headers=user_token_headers,
        params={"name": "x"},
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert resp.json()["detail"] == "Speaker profile not found"


def test_update_profile_malformed_uuid_400(client, user_token_headers):
    resp = client.put(
        f"{PREFIX}/profiles/not-a-uuid", headers=user_token_headers, params={"name": "x"}
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["detail"] == "Invalid UUID format: not-a-uuid"


def test_delete_profile_owner_202(client, user_token_headers, normal_user, db_session, monkeypatch):
    """The owner's delete removes the row and queues the purge that proves it (#1132)."""
    queued = capture_purges(monkeypatch)
    prof = _make_profile(db_session, normal_user)
    resp = client.delete(f"{PREFIX}/profiles/{prof.uuid}", headers=user_token_headers)
    assert_profile_delete_accepted(resp, queued, str(prof.uuid), [])
    assert db_session.query(SpeakerProfile).filter(SpeakerProfile.id == prof.id).first() is None


def test_delete_profile_nonexistent_404(client, user_token_headers):
    resp = client.delete(f"{PREFIX}/profiles/{uuid.uuid4()}", headers=user_token_headers)
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert resp.json()["detail"] == "Speaker profile not found"


def test_delete_profile_unassigns_speakers(
    client, user_token_headers, normal_user, db_session, monkeypatch
):
    """Deleting a profile unassigns its speakers (profile_id -> None) not delete; the purge it
    queues names them, so their voiceprint documents go with the profile (#1132)."""
    queued = capture_purges(monkeypatch)
    prof = _make_profile(db_session, normal_user)
    mf, spk = _make_file_and_speaker(db_session, normal_user)
    spk.profile_id = prof.id
    db_session.commit()
    spk_id = spk.id

    resp = client.delete(f"{PREFIX}/profiles/{prof.uuid}", headers=user_token_headers)
    assert_profile_delete_accepted(resp, queued, str(prof.uuid), [spk_id])
    db_session.expire_all()
    surviving = db_session.query(Speaker).filter(Speaker.id == spk_id).first()
    assert surviving is not None
    assert surviving.profile_id is None


# ---------------------------------------------------------------------------
# confirm-gender
# ---------------------------------------------------------------------------


def test_confirm_gender_owner_200(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user)
    resp = client.post(
        f"{PREFIX}/profiles/{prof.uuid}/confirm-gender",
        headers=user_token_headers,
        params={"gender": "female"},
    )
    assert resp.status_code == status.HTTP_200_OK, resp.json()
    assert resp.json()["predicted_gender"] == "female"


def test_confirm_gender_invalid_value_400(client, user_token_headers, normal_user, db_session):
    """An out-of-domain gender value → 400 (validated in-body, BEFORE the 404/403
    lookup), so even a nonexistent profile returns 400 here."""
    resp = client.post(
        f"{PREFIX}/profiles/{uuid.uuid4()}/confirm-gender",
        headers=user_token_headers,
        params={"gender": "other"},
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["detail"] == "Gender must be 'male' or 'female'"


def test_confirm_gender_missing_param_422(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user)
    resp = client.post(f"{PREFIX}/profiles/{prof.uuid}/confirm-gender", headers=user_token_headers)
    assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY


# ---------------------------------------------------------------------------
# Avatar upload validation (MinIO live; we exercise the validation gates that
# reject BEFORE any storage I/O so no real object is created)
# ---------------------------------------------------------------------------


def test_avatar_upload_invalid_type_400(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user)
    files = {"file": ("note.txt", io.BytesIO(b"not an image"), "text/plain")}
    resp = client.post(
        f"{PREFIX}/profiles/{prof.uuid}/avatar", headers=user_token_headers, files=files
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["detail"].startswith("Invalid file type")


def test_avatar_upload_too_large_400(client, user_token_headers, normal_user, db_session):
    prof = _make_profile(db_session, normal_user)
    big = io.BytesIO(b"\x00" * (2 * 1024 * 1024 + 1))
    files = {"file": ("big.png", big, "image/png")}
    resp = client.post(
        f"{PREFIX}/profiles/{prof.uuid}/avatar", headers=user_token_headers, files=files
    )
    assert resp.status_code == status.HTTP_400_BAD_REQUEST
    assert resp.json()["detail"] == "File too large. Maximum size is 2MB."


def test_avatar_upload_nonexistent_profile_404(client, user_token_headers):
    files = {"file": ("a.png", io.BytesIO(b"\x89PNG"), "image/png")}
    resp = client.post(
        f"{PREFIX}/profiles/{uuid.uuid4()}/avatar", headers=user_token_headers, files=files
    )
    assert resp.status_code == status.HTTP_404_NOT_FOUND
    assert resp.json()["detail"] == "Speaker profile not found"


def test_delete_avatar_owner_204_noop(client, user_token_headers, normal_user, db_session):
    """Deleting an avatar on a profile that has none is a no-op 204."""
    prof = _make_profile(db_session, normal_user)
    resp = client.delete(f"{PREFIX}/profiles/{prof.uuid}/avatar", headers=user_token_headers)
    assert resp.status_code == status.HTTP_204_NO_CONTENT


# ---------------------------------------------------------------------------
# Speaker collections
# ---------------------------------------------------------------------------


def test_list_profiles_by_collection_owner_empty_200(
    client, user_token_headers, normal_user, db_session
):
    """Owner filtering by their OWN (empty) collection passes the ownership gate
    and returns an empty page — pins the happy collection-filter path."""
    col = _make_collection(db_session, normal_user)
    resp = client.get(
        f"{PREFIX}/profiles",
        headers=user_token_headers,
        params={"collection_uuid": str(col.uuid)},
    )
    assert resp.status_code == status.HTTP_200_OK
    assert resp.json() == {"items": [], "next_cursor": None}

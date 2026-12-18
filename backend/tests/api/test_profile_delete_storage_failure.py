"""``DELETE /speaker-profiles/profiles/{uuid}``: 202 plus a purge, and no success on a storage failure.

Before issue #1132 an avatar that could not be deleted was only logged: the route answered 204
with the object still in the bucket. Now the avatar goes first and verified; a failure is a 503
and nothing has changed (the row, the speaker links and the index are all as they were).
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi import status

import app.services.storage.objects as objects_minio_service
from app.core.exceptions import StorageError
from app.models.speaker import Speaker
from app.models.speaker import SpeakerProfile
from app.services.live import voiceprint_events
from app.services.speakers import speaker_cleanup
from app.services.speakers.speaker_rename_tracker import SpeakerRenameTracker
from app.tasks.privacy.privacy_purge_task import privacy_purge_task
from tests.fixtures.speaker_cleanup_seams import make_speaker


@pytest.fixture
def world(gov, monkeypatch):
    """A profile with an avatar and one linked speaker, the broker and the index stubbed."""
    queued: list[dict[str, Any]] = []
    removed: list[str] = []
    monkeypatch.setattr(
        privacy_purge_task, "apply_async", lambda args=None, kwargs=None, **o: queued.append(kwargs)
    )
    monkeypatch.setattr(voiceprint_events, "publish_scope_changed", lambda **kw: True)
    monkeypatch.setattr(speaker_cleanup, "reconcile_speaker_impact", lambda db, impact: [])
    monkeypatch.setattr(SpeakerRenameTracker, "flush", lambda self, db: None)
    monkeypatch.setattr(
        objects_minio_service, "delete_prefix", lambda prefix: removed.append(prefix)
    )

    profile_uuid = uuid.uuid4()
    profile = SpeakerProfile(
        uuid=profile_uuid,
        user_id=gov.alice.id,
        organization_id=gov.org.id,
        name="Alice's contact",
        avatar_path=f"avatars/{gov.alice.id}/{profile_uuid}/abc.png",
    )
    gov.db.add(profile)
    gov.db.flush()
    speaker = make_speaker(gov.db, gov.alice, gov.file(gov.alice), name="SPEAKER_00")
    speaker.profile_id = profile.id
    gov.db.commit()
    return type(
        "World", (), {"profile": profile, "speaker": speaker, "queued": queued, "removed": removed}
    )


def test_an_avatar_that_cannot_be_deleted_is_a_503_and_changes_nothing(
    gov, client, world, monkeypatch
):
    def refuse(prefix: str) -> None:
        raise StorageError("Error deleting files: some object versions remain")

    monkeypatch.setattr(objects_minio_service, "delete_prefix", refuse)

    with gov.acting_as(gov.alice):
        response = client.delete(f"/api/speaker-profiles/profiles/{world.profile.uuid}")

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    gov.db.expire_all()
    assert gov.db.get(SpeakerProfile, world.profile.id) is not None
    assert gov.db.get(Speaker, world.speaker.id).profile_id == world.profile.id
    assert world.queued == [], "no purge may be queued for a delete that did not happen"


def test_a_delete_is_202_with_the_purge_that_proves_it(gov, client, world):
    profile_id, profile_uuid, speaker_id = world.profile.id, world.profile.uuid, world.speaker.id

    with gov.acting_as(gov.alice):
        response = client.delete(f"/api/speaker-profiles/profiles/{profile_uuid}")

    assert response.status_code == status.HTTP_202_ACCEPTED, response.text
    gov.db.expire_all()
    assert gov.db.get(SpeakerProfile, profile_id) is None
    assert gov.db.get(Speaker, speaker_id).profile_id is None  # unlinked, as before
    # The avatar directory (every key a past upload left) went before the row did.
    assert world.removed == [f"avatars/{gov.alice.id}/{profile_uuid}/"]
    (call,) = world.queued
    assert call["purge_reason"] == "profile_delete" and call["targets"] == ["voiceprints"]
    # The link is gone by now, so the purge names the speakers by the snapshot taken first.
    assert call["scope"]["speaker_ids"] == [speaker_id]
    assert call["scope"]["profile_uuids"] == [str(profile_uuid)]
    assert response.json() == {"purge_task_id": response.json()["purge_task_id"]}


def test_a_stranger_cannot_delete_it_and_the_avatar_stays(gov, client, world):
    with gov.acting_as(gov.outsider, org=None):
        response = client.delete(f"/api/speaker-profiles/profiles/{world.profile.uuid}")

    # Out of the profile's tenant it is a missing profile.
    assert response.status_code == status.HTTP_404_NOT_FOUND
    assert world.removed == [] and world.queued == []


def test_a_purge_that_cannot_be_queued_is_said_not_swallowed(gov, client, world, monkeypatch):
    def down(args=None, kwargs=None, **options):
        raise OSError("broker down")

    monkeypatch.setattr(privacy_purge_task, "apply_async", down)
    with gov.acting_as(gov.alice):
        response = client.delete(f"/api/speaker-profiles/profiles/{world.profile.uuid}")

    assert response.status_code == status.HTTP_503_SERVICE_UNAVAILABLE
    assert "deleted" in response.json()["detail"]

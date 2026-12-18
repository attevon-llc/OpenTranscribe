"""A pre-rendered playback object (``media_file.playback_path``) is destroyed and revoked with its file.

DEFECT THIS CATCHES: ``playback_path`` is a third media object beside the original and the thumbnail
(it holds the pre-rendered playlist under ``playback.storage_mode = pre_render``, and held the stored
AAC copy before v0.8.0). Purge, account purge and takedown tag/untag must keep handling it, or a
deleted or taken-down file leaves playable bytes behind. Object storage is an in-memory fake;
Postgres is the real savepoint session.
"""

from __future__ import annotations

import pytest

from app.models.media import MediaFile
from app.services.playback import purge_service

pytestmark = pytest.mark.unit


class FakeStore:
    """The object store, in memory."""

    def __init__(self) -> None:
        self.objects: set[str] = set()
        self.tags: list[tuple[str, bool]] = []

    def delete_file(self, object_name: str) -> None:
        self.objects.discard(object_name)

    def delete_prefix(self, prefix: str) -> None:
        """A stored pre-render is a prefix (``pre_render_storage.delete_playback_artifact``)."""
        self.objects -= {key for key in self.objects if key.startswith(prefix)}

    def write_object_quarantine_tag(self, object_name, quarantined, **_kw):
        from app.services.storage.object_controls import QuarantineTagWrite

        self.tags.append((object_name, quarantined))
        return QuarantineTagWrite("applied" if object_name in self.objects else "absent")


@pytest.fixture
def store(monkeypatch) -> FakeStore:
    import app.services.storage.object_controls as object_controls_minio_service
    import app.services.storage.objects as objects_minio_service

    fake = FakeStore()
    monkeypatch.setattr(objects_minio_service, "delete_file", fake.delete_file)
    monkeypatch.setattr(objects_minio_service, "delete_prefix", fake.delete_prefix)
    monkeypatch.setattr(
        object_controls_minio_service,
        "write_object_quarantine_tag",
        fake.write_object_quarantine_tag,
    )
    monkeypatch.setattr(
        "app.services.storage.storage_presign_identity.presign_identity_available", lambda: True
    )
    monkeypatch.setattr(
        "app.services.takedown.media_revocation_cache.remove_cache_copies", lambda *_a, **_k: []
    )
    monkeypatch.setattr(purge_service.celery_app, "send_task", lambda *a, **k: None)
    return fake


def _row(db, user, store: FakeStore) -> MediaFile:
    row = MediaFile(
        filename="a.aiff",
        storage_path=f"user_{user.id}/f/a.aiff",
        playback_path=f"user_{user.id}/f/a.aiff.hls/main.m3u8",
        content_type="audio/x-aiff",
        file_size=10,
        user_id=user.id,
        status="completed",
    )
    db.add(row)
    db.commit()
    store.objects.update({str(row.storage_path), str(row.playback_path)})
    return row


def test_deleting_the_file_deletes_its_playback_object(normal_user, db_session, store, monkeypatch):
    """The canonical purge (single delete, bulk, retention, GDPR) takes the copy too."""
    from app.services.files import file_cleanup_service as fcs
    from app.services.media import video_processing_service

    class _NoDerivedCache:
        """The subtitle/extracted-audio cache is a separate store, out of scope here."""

        def __init__(self, *_args) -> None:
            pass

        def clear_derived_cache(self, *_args) -> None:
            pass

    monkeypatch.setattr(fcs, "_cleanup_opensearch_for_file", lambda target, file_uuid: [])
    monkeypatch.setattr(fcs, "_refresh_surviving_centroids", lambda db, owner_id, plan: [])
    monkeypatch.setattr("app.services.storage.minio_bucket_admin.MinIOService", lambda: None)
    monkeypatch.setattr(video_processing_service, "VideoProcessingService", _NoDerivedCache)
    row = _row(db_session, normal_user, store)
    playback, original = str(row.playback_path), str(row.storage_path)

    result = fcs.purge_media_file(db_session, row)

    assert result["deleted"] is True, result
    assert result["residual_errors"] == []
    assert original not in store.objects
    assert playback not in store.objects


def test_account_purge_plan_names_the_playback_object(normal_user, db_session, store):
    from app.services.accounts import account_purge

    row = _row(db_session, normal_user, store)

    plan = account_purge.load_account_purge_plans(db_session, normal_user.id)

    assert [f["playback_path"] for f in plan.files] == [row.playback_path]


def test_takedown_revokes_and_release_restores_the_playback_object(admin_user, db_session, store):
    from app.services.takedown.takedown_service import TakedownActor
    from app.services.takedown.takedown_service import quarantine_file
    from app.services.takedown.takedown_service import release_file

    row = _row(db_session, admin_user, store)

    quarantine_file(
        db_session,
        row,
        actor=TakedownActor.platform(admin_user),
        reason="dmca",
        legal_hold=False,
        operator_action_reason="operator action (test)",
    )
    assert (row.playback_path, True) in store.tags

    release_file(db_session, row, actor=TakedownActor.platform(admin_user), clear_legal_hold=False)
    assert (row.playback_path, False) in store.tags

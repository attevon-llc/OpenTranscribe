"""Tests for derived-cache management: prefixing, retention resolution, admin API.

Derived assets (subtitle-embedded videos + extracted audio) live under the
processed-videos/derived/ prefix so a single MinIO lifecycle rule can auto-expire
them. Retention is DB-over-env so admin UI changes apply with no redeploy.
"""

import uuid
from types import SimpleNamespace

import pytest
from fastapi import status

from app.core.config import settings
from app.models.media import MediaFile
from app.services.media.video_processing_service import VideoProcessingService
from app.services.storage.minio_bucket_admin import MinIOService
from app.services.system import cache_management_service
from app.services.system import system_settings_service


@pytest.fixture(autouse=True)
def _stub_object_storage(monkeypatch):
    """Neutralize MinIO I/O (unreachable in the SKIP_S3 test env).

    Leaves the real logic under test — cache-key prefixing, DB-backed retention
    resolution, and endpoint auth/schema — fully exercised.
    """
    monkeypatch.setattr(VideoProcessingService, "_ensure_cache_bucket_exists", lambda self: None)
    monkeypatch.setattr(MinIOService, "prefix_stats", lambda self, b, p: (0, 0))
    monkeypatch.setattr(MinIOService, "delete_prefix", lambda self, b, p: 0)
    monkeypatch.setattr(MinIOService, "ensure_prefix_expiry", lambda self, *a, **k: None)
    monkeypatch.setattr(MinIOService, "remove_lifecycle_rule", lambda self, *a, **k: None)
    monkeypatch.setattr(MinIOService, "delete_object", lambda self, b, k: None)
    # Module-level delete_file is imported lazily inside the cleanup helper.
    import app.services.storage.objects as objects_minio_service

    monkeypatch.setattr(objects_minio_service, "delete_file", lambda path: None)


class TestDerivedCachePrefix:
    """All derived cache keys must live under the derived/ lifecycle prefix."""

    def _svc(self):
        return VideoProcessingService(MinIOService())

    def test_video_cache_key_is_prefixed(self):
        svc = self._svc()
        key = svc.generate_cache_key(
            1, "meeting.mp4", include_speakers=True, redaction_fingerprint=""
        )
        assert key.startswith("derived/")
        assert key.endswith("_with_speakers.mp4")

    def test_a_masking_policy_gets_its_own_cache_key(self):
        """Burned-in text cannot be masked afterwards, so the key names the policy.

        Sharing one key across policies is what let an already-cached unmasked render
        keep being served after an admin turned ``force_export_redacted`` on (#85).
        """
        svc = self._svc()
        unmasked = svc.generate_cache_key(
            1, "meeting.mp4", include_speakers=True, redaction_fingerprint=""
        )
        masked = svc.generate_cache_key(
            1, "meeting.mp4", include_speakers=True, redaction_fingerprint="abc123def456"
        )
        other_policy = svc.generate_cache_key(
            1, "meeting.mp4", include_speakers=True, redaction_fingerprint="0123456789ab"
        )
        assert unmasked == "derived/1_meeting_with_speakers.mp4"
        assert masked == "derived/1_meeting_with_speakers_rabc123def456.mp4"
        assert len({unmasked, masked, other_policy}) == 3

    def test_two_files_sharing_a_filename_do_not_share_a_cache_object(self):
        """`file_id` was an accepted parameter the key never used.

        The key was filename-derived only, in ONE bucket with no user in it, so two
        people who each uploaded "meeting.mp4" were served each other's derived
        artifact — and since #85 that artifact can be a burned-in VIDEO, i.e. one
        user's recording rendered for another.

        Measured against HEAD before the fix: file 11 and file 9999 both produced
        `derived/meeting_with_speakers.mp4`.
        """
        svc = self._svc()
        mine = svc.generate_cache_key(
            11, "meeting.mp4", include_speakers=True, redaction_fingerprint=""
        )
        theirs = svc.generate_cache_key(
            9999, "meeting.mp4", include_speakers=True, redaction_fingerprint=""
        )
        assert mine != theirs, "two different files still share one cache object"
        assert mine == "derived/11_meeting_with_speakers.mp4"
        assert theirs == "derived/9999_meeting_with_speakers.mp4"

    def test_the_id_prefix_cannot_be_confused_with_a_longer_id(self):
        """`11_` must not prefix-match `119_`, or a delete sweeps another file.

        The sweep in `_masked_video_cache_keys` lists by `derived/{id}_{base}_`, so
        an id that is a numeric prefix of another is the case that would turn a
        fixed collision into a destructive one.
        """
        svc = self._svc()
        short = svc.generate_cache_key(
            11, "meeting.mp4", include_speakers=True, redaction_fingerprint=""
        )
        longer = svc.generate_cache_key(
            119, "meeting.mp4", include_speakers=True, redaction_fingerprint=""
        )
        assert not longer.startswith(short.removesuffix("_with_speakers.mp4"))
        assert short != longer

    def test_the_audio_masked_copy_key_leads_with_the_file_id_under_derived(self):
        svc = self._svc()
        assert (
            svc.audio_mask_cache_key(7, "meeting.mp4", "0123456789ab", "mp4")
            == "derived/7_meeting_amask_0123456789ab.mp4"
        )
        assert (
            svc.audio_mask_cache_key(7, "call.mp3", "0123456789ab", "m4a")
            == "derived/7_call_amask_0123456789ab.m4a"
        )

    def test_audio_cache_keys_are_prefixed(self):
        svc = self._svc()
        assert svc.audio_cache_key(7, "meeting.mp4", "mp3") == "derived/7_meeting_audio_mp3.mp3"
        assert svc.audio_cache_key(7, "meeting.mp4", "wav") == "derived/7_meeting_audio_wav.wav"
        assert (
            svc.audio_cache_key(7, "meeting.mp4", "original") == "derived/7_meeting_audio_original"
        )

    def test_two_files_with_one_filename_never_share_extracted_audio(self):
        svc = self._svc()
        assert svc.audio_cache_key(7, "meeting.mp4", "mp3") != svc.audio_cache_key(
            8, "meeting.mp4", "mp3"
        )


class TestRetentionResolution:
    """DB setting overrides the env baseline; absence falls back to env."""

    def test_defaults_to_env_when_unset(self, db_session):
        # No DB override -> env default.
        assert (
            cache_management_service.resolve_retention_days(db_session)
            == settings.DERIVED_CACHE_RETENTION_DAYS
        )

    def test_db_override_wins(self, db_session):
        system_settings_service.set_setting(
            db_session, cache_management_service.RETENTION_SETTING_KEY, 21
        )
        assert cache_management_service.resolve_retention_days(db_session) == 21


class TestCacheConfigEndpoints:
    def test_get_requires_admin(self, client, auth_headers):
        resp = client.get("/api/admin/settings/cache-config", headers=auth_headers)
        assert resp.status_code == status.HTTP_403_FORBIDDEN

    def test_get_returns_config(self, client, admin_auth_headers):
        resp = client.get("/api/admin/settings/cache-config", headers=admin_auth_headers)
        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["prefix"] == "derived/"
        assert "retention_days" in data
        assert "object_count" in data
        assert "total_bytes" in data

    def test_put_updates_retention(self, client, admin_auth_headers, db_session):
        resp = client.put(
            "/api/admin/settings/cache-config",
            headers=admin_auth_headers,
            json={"retention_days": 30},
        )
        assert resp.status_code == status.HTTP_200_OK
        assert resp.json()["retention_days"] == 30
        # Persisted to DB (survives a fresh resolution).
        assert cache_management_service.resolve_retention_days(db_session) == 30

    def test_put_rejects_out_of_range(self, client, admin_auth_headers):
        resp = client.put(
            "/api/admin/settings/cache-config",
            headers=admin_auth_headers,
            json={"retention_days": 99999},
        )
        assert resp.status_code == status.HTTP_422_UNPROCESSABLE_ENTITY

    def test_clear_returns_count(self, client, admin_auth_headers):
        resp = client.post("/api/admin/settings/cache-config/clear", headers=admin_auth_headers)
        assert resp.status_code == status.HTTP_200_OK
        assert "deleted" in resp.json()
        assert isinstance(resp.json()["deleted"], int)


class TestClearCacheOnDelete:
    """Deleting a file must clear its derived cache (no orphaned duplicates)."""

    def test_clear_derived_cache_targets_all_variants(self, db_session, sample_user, monkeypatch):
        file = MediaFile(
            uuid=str(uuid.uuid4()),
            filename="talk.mp4",
            storage_path="media/test/talk.mp4",
            content_type="video/mp4",
            file_size=1024,
            user_id=sample_user.id,
            status="completed",
            is_public=False,
        )
        db_session.add(file)
        db_session.commit()
        db_session.refresh(file)

        deleted: list[str] = []

        def _record_delete(bucket: str, keys: list[str]) -> int:
            deleted.extend(keys)
            return len(keys)

        svc = VideoProcessingService(MinIOService())
        monkeypatch.setattr(svc.minio_service, "delete_objects", _record_delete)

        # Policy-specific renders (#85) cannot be named by a pure function -- one file
        # owns one video per redaction policy that ever rendered it -- so the sweep
        # lists them. `talk_2_...` is a DIFFERENT file whose name shares the prefix.
        class _Obj:
            def __init__(self, name):
                self.object_name = name

        fid = int(file.id)
        monkeypatch.setattr(
            svc.minio_service,
            "list_objects",
            lambda bucket, prefix=None, recursive=False: [
                _Obj(f"derived/{fid}_talk_with_speakers_rdeadbeef1234.mp4"),
                _Obj(f"derived/{fid}_talk_no_speakers_r0123456789ab.mp4"),
                # Same owner, a name that shares the prefix — what the regex guards.
                _Obj(f"derived/{fid}_talk_2_with_speakers_rfeedface5678.mp4"),
                # A DIFFERENT file whose id shares a numeric prefix. Before the id
                # led the key these two were indistinguishable; the sweep must not
                # reach across into it.
                _Obj(f"derived/{fid}9_talk_with_speakers_rcafebabe9999.mp4"),
                # Audio-masked copies (#1196 phase 2): one per set of silenced intervals.
                _Obj(f"derived/{fid}_talk_amask_0123456789ab.mp4"),
                _Obj(f"derived/{fid}_talk_amask_fedcba987654.m4a"),
                _Obj(f"derived/{fid}_talk_2_amask_0123456789ab.mp4"),
                _Obj(f"derived/{fid}9_talk_amask_0123456789ab.mp4"),
            ],
        )
        # `clear_cache_for_media_file` took a caller-owned Session and issued its five
        # MinIO deletes through it. It is gone; `clear_derived_cache` takes no session,
        # so the caller resolves the filename in a short read that closes first.
        svc.clear_derived_cache(int(file.id), str(file.filename))

        # Both video variants + all three audio variants, all under derived/.
        assert all(k.startswith("derived/") for k in deleted)
        assert f"derived/{fid}_talk_with_speakers.mp4" in deleted
        assert f"derived/{fid}_talk_no_speakers.mp4" in deleted
        assert f"derived/{fid}_talk_audio_mp3.mp3" in deleted
        # ...plus every masked render, or a deleted file leaves a video of its
        # transcript behind in object storage.
        assert f"derived/{fid}_talk_with_speakers_rdeadbeef1234.mp4" in deleted
        assert f"derived/{fid}_talk_no_speakers_r0123456789ab.mp4" in deleted
        assert f"derived/{fid}_talk_2_with_speakers_rfeedface5678.mp4" not in deleted, (
            "the sweep must not delete a neighbouring file whose name shares the prefix"
        )
        assert f"derived/{fid}9_talk_with_speakers_rcafebabe9999.mp4" not in deleted, (
            "the sweep must not reach into a file whose ID shares a numeric prefix"
        )
        assert f"derived/{fid}_talk_audio_wav.wav" in deleted
        assert f"derived/{fid}_talk_audio_original" in deleted
        # ...and every audio-masked copy: a deleted file must not leave a recording of what its
        # reader was allowed to hear, nor reach into a neighbour's.
        assert f"derived/{fid}_talk_amask_0123456789ab.mp4" in deleted
        assert f"derived/{fid}_talk_amask_fedcba987654.m4a" in deleted
        assert f"derived/{fid}_talk_2_amask_0123456789ab.mp4" not in deleted
        assert f"derived/{fid}9_talk_amask_0123456789ab.mp4" not in deleted


class TestCanonicalDestroy:
    """All delete paths funnel through one purge_media_file implementation."""

    def _make_completed_file(self, db_session, sample_user, name="purge.mp4"):
        f = MediaFile(
            uuid=str(uuid.uuid4()),
            filename=name,
            storage_path=f"media/test/{name}",
            content_type="video/mp4",
            file_size=1024,
            user_id=sample_user.id,
            status="completed",
            is_public=False,
        )
        db_session.add(f)
        db_session.commit()
        db_session.refresh(f)
        return f

    def test_purge_deletes_db_row(self, db_session, sample_user):
        from app.services.files import file_cleanup_service

        f = self._make_completed_file(db_session, sample_user)
        fid = int(f.id)
        result = file_cleanup_service.purge_media_file(db_session, f)
        assert result["deleted"] is True
        assert db_session.query(MediaFile).filter(MediaFile.id == fid).first() is None

    def test_auto_delete_alias_destroys_via_canonical_path(self, db_session, sample_user):
        """The retention/orphan alias produces the same destroy as purge_media_file."""
        from app.services.files import file_cleanup_service

        f = self._make_completed_file(db_session, sample_user, name="retention.mp4")
        fid = int(f.id)
        result = file_cleanup_service.auto_delete_media_file(db_session, f)
        assert result["deleted"] is True
        assert db_session.query(MediaFile).filter(MediaFile.id == fid).first() is None

    def test_interactive_delete_routes_through_purge(self, db_session, sample_user, monkeypatch):
        """An interactive delete trashes; the trash's purge destroys via the canonical path.

        Since #1101 ``crud.delete_media_file`` (single/bulk/force) only moves the file to the
        trash. The destroy is ``trash_purge``'s, and it must still be ``purge_media_file``.
        """
        import contextlib

        from sqlalchemy import text

        from app.api.endpoints.files import crud
        from app.services.files import file_cleanup_service
        from app.services.trash import trash_purge

        f = self._make_completed_file(db_session, sample_user, name="interactive.mp4")
        fid = int(f.id)

        called = {}
        real_purge = file_cleanup_service.purge_media_file

        def spy(db, file, **kwargs):
            called["hit"] = True
            return real_purge(db, file, **kwargs)

        monkeypatch.setattr(file_cleanup_service, "purge_media_file", spy)

        @contextlib.contextmanager
        def _same_session():
            yield db_session
            db_session.commit()

        monkeypatch.setattr(trash_purge, "session_scope", _same_session)

        crud.delete_media_file(db_session, str(f.uuid), sample_user)
        assert "hit" not in called, "the interactive delete destroyed instead of trashing"
        db_session.execute(
            text("UPDATE media_file SET purge_after = now() - interval '1 hour' WHERE id = :i"),
            {"i": fid},
        )
        db_session.commit()

        trash_purge.purge_due(file_ids=[fid])
        assert called.get("hit") is True
        assert db_session.query(MediaFile).filter(MediaFile.id == fid).first() is None


class TestLegacyAudioReclaimOnce:
    """The startup wrapper sets its flag only after a complete pass."""

    def _result(self, complete: bool):
        return cache_management_service.LegacyAudioReclaim(10, 2, 2 if complete else 1, 0, complete)

    def test_an_incomplete_pass_runs_again_and_a_complete_one_does_not(
        self, db_session, monkeypatch
    ):
        from app.services.system import system_settings_service

        key = cache_management_service.LEGACY_AUDIO_RECLAIM_KEY
        # Backend startup runs the real pass and persists this flag, so any stack that has ever
        # started holds True here; the test must set the state it is about, not inherit it.
        system_settings_service.set_setting(db_session, key, False, "test start state")
        passes = iter([self._result(False), self._result(True)])
        calls: list[int] = []

        def _reclaim():
            calls.append(1)
            return next(passes)

        monkeypatch.setattr(cache_management_service, "reclaim_legacy_audio_cache", _reclaim)

        first = cache_management_service.reclaim_legacy_audio_cache_once(db_session)
        assert first is not None and first.complete is False
        assert system_settings_service.get_setting_bool(db_session, key, False) is False
        second = cache_management_service.reclaim_legacy_audio_cache_once(db_session)
        assert second is not None and second.complete is True
        assert system_settings_service.get_setting_bool(db_session, key, False) is True
        assert cache_management_service.reclaim_legacy_audio_cache_once(db_session) is None
        assert len(calls) == 2


class TestLegacyReclaim:
    """Upgrade reclaim removes pre-prefix root-level derived objects only."""

    def test_reclaim_deletes_only_root_level_objects(self, monkeypatch):
        import app.services.storage.client as client_minio_service

        class _Obj:
            def __init__(self, name):
                self.object_name = name

        listed = [
            _Obj("video_with_speakers.mp4"),  # legacy root → delete
            _Obj("clip_audio_mp3.mp3"),  # legacy root → delete
            _Obj("derived/new_with_speakers.mp4"),  # managed → keep
            _Obj("bulk/job123.zip"),  # managed → keep
        ]
        removed = []

        def fake_list(bucket, recursive=True):
            return iter(listed)

        def fake_remove(bucket, delete_objects):
            for d in delete_objects:
                removed.append(d.name)
            return iter([])  # no errors

        # remove_completely first asks the bucket whether it is versioned; unanswered, that is a
        # real network call (only a developer's local MinIO ever answered it). An unversioned
        # bucket takes the plain-delete path this test is about.
        monkeypatch.setattr(
            client_minio_service.minio_client,
            "get_bucket_versioning",
            lambda bucket: SimpleNamespace(status=None),
        )
        monkeypatch.setattr(client_minio_service.minio_client, "list_objects", fake_list)
        monkeypatch.setattr(client_minio_service.minio_client, "remove_objects", fake_remove)

        count = cache_management_service.reclaim_legacy_derived_cache()
        assert count == 2
        assert set(removed) == {"video_with_speakers.mp4", "clip_audio_mp3.mp3"}

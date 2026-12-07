"""The recording a reader is handed, when their policy masks the audio (#1196 phase 2).

Every route here reads the REAL policy resolver and the real cached spans. Object storage and the
engine are the only stand-ins: whether the masked copy is already in the derived cache, the
presigned URL, and the Celery dispatch. What is asserted is what the reader receives: the
masked object, never the original's key, while the policy asks for it.
"""

from __future__ import annotations

import uuid
from unittest import mock

import pytest
from fastapi import status

from app.models.media import MediaFile
from app.models.media import TranscriptSegment
from app.models.prompt import UserSetting
from app.services.system_settings_service import set_setting
from app.services.video_processing_service import VideoProcessingService

pytestmark = pytest.mark.xdist_group("redaction_system_settings")

ORIGINAL_KEY = "media/test/original-amask.mp4"
TEXT = "Damn it, call me."


@pytest.fixture(autouse=True)
def _storage(monkeypatch):
    """No object storage: the cache bucket exists, and the copy is there only when told."""
    monkeypatch.setattr(VideoProcessingService, "_ensure_cache_bucket_exists", lambda self: None)
    state = {"cached": False}
    monkeypatch.setattr(
        VideoProcessingService, "is_video_cached", lambda self, key: state["cached"]
    )
    monkeypatch.setattr(
        "app.services.minio_service.get_presigned_download_url",
        lambda key, **kw: f"https://cache.invalid/{kw.get('bucket_name')}/{key}",
    )
    monkeypatch.setattr(
        "app.services.minio_service.get_file_url", lambda key, **kw: f"https://media.invalid/{key}"
    )
    monkeypatch.setattr("app.api.endpoints.files.single_file.env_bool", lambda name: False)
    return state


@pytest.fixture
def dispatched():
    with mock.patch("app.tasks.redaction_media_task.render_masked_media_task.delay") as delay:
        yield delay


@pytest.fixture
def no_redis_guard(monkeypatch):
    """The dispatch guard is free: nothing else holds this render."""
    request_redis = mock.MagicMock()
    request_redis.set.return_value = True
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: request_redis)


def _file(db_session, owner, *, redaction_status="done") -> MediaFile:
    media_file = MediaFile(
        uuid=str(uuid.uuid4()),
        filename="amask.mp4",
        storage_path=ORIGINAL_KEY,
        content_type="video/mp4",
        file_size=1024,
        user_id=owner.id,
        status="completed",
        redaction_status=redaction_status,
    )
    db_session.add(media_file)
    db_session.commit()
    db_session.refresh(media_file)
    db_session.add(
        TranscriptSegment(
            uuid=str(uuid.uuid4()),
            media_file_id=media_file.id,
            start_time=0.0,
            end_time=3.0,
            text=TEXT,
            redactions=[
                {
                    "char_start": 0,
                    "char_end": 4,
                    "category": "profanity",
                    "entity_type": "PROFANITY",
                    "detector": "wordlist",
                }
            ],
        )
    )
    db_session.commit()
    return media_file


def _opt_in(db_session, user, **extra: str) -> None:
    prefs = {
        "redaction_enabled": "true",
        "redaction_categories": '["profanity"]',
        "redaction_mask_audio": "true",
        **extra,
    }
    for key, value in prefs.items():
        db_session.add(UserSetting(user_id=user.id, setting_key=key, setting_value=value))
    db_session.commit()


def _stream(client, headers, media_file, **params):
    return client.get(
        f"/api/files/{media_file.uuid}/stream-url",
        params={"media_type": "video", **params},
        headers=headers,
    )


def test_a_reader_who_did_not_opt_in_streams_the_original(
    client, user_token_headers, normal_user, db_session, _storage
):
    media_file = _file(db_session, normal_user)
    body = _stream(client, user_token_headers, media_file).json()
    assert ORIGINAL_KEY in body["url"] and body["playback"] != "redacted"


def test_an_opted_in_reader_waits_with_a_202_and_a_render_is_queued_once(
    client, user_token_headers, normal_user, db_session, dispatched, no_redis_guard
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    response = _stream(client, user_token_headers, media_file)
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.headers["retry-after"] == "3"
    assert response.json()["status"] == "preparing" and response.json()["forced"] is False
    dispatched.assert_called_once()
    assert dispatched.call_args.kwargs["file_id"] == media_file.id
    assert dispatched.call_args.kwargs["user_id"] == normal_user.id


def test_the_masked_copy_is_streamed_never_the_original_once_it_exists(
    client, user_token_headers, normal_user, db_session, _storage
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    _storage["cached"] = True
    body = _stream(client, user_token_headers, media_file).json()
    assert body["playback"] == "redacted" and body["content_type"] == "video/mp4"
    assert "_amask_" in body["url"] and ORIGINAL_KEY not in body["url"], body


def test_an_admin_floor_marks_the_wait_as_forced(
    client, user_token_headers, normal_user, db_session, dispatched, no_redis_guard
):
    media_file = _file(db_session, normal_user)
    set_setting(db_session, "redaction.force_profanity", "true")
    set_setting(db_session, "redaction.force_mask_audio", "true")
    db_session.commit()
    response = _stream(client, user_token_headers, media_file)
    assert response.status_code == status.HTTP_202_ACCEPTED
    assert response.json()["forced"] is True


def test_an_unfinished_scan_withholds_the_media_with_a_409(
    client, user_token_headers, normal_user, db_session, dispatched
):
    media_file = _file(db_session, normal_user, redaction_status="processing")
    _opt_in(db_session, normal_user)
    response = _stream(client, user_token_headers, media_file)
    assert response.status_code == status.HTTP_409_CONFLICT
    dispatched.assert_not_called()


def test_the_owner_can_ask_for_the_unmasked_audio_but_not_under_a_locked_category(
    client, user_token_headers, normal_user, db_session, _storage
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    revealed = _stream(client, user_token_headers, media_file, redact="false").json()
    assert ORIGINAL_KEY in revealed["url"], revealed

    set_setting(db_session, "redaction.force_profanity", "true")
    db_session.commit()
    _storage["cached"] = True
    locked = _stream(client, user_token_headers, media_file, redact="false").json()
    assert locked["playback"] == "redacted", locked


def test_a_download_of_the_original_is_the_masked_copy_for_a_masked_reader(
    client, user_token_headers, normal_user, db_session, _storage
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    _storage["cached"] = True
    response = client.post(
        f"/api/files/{media_file.uuid}/prepare-download",
        params={"mode": "video_original"},
        headers=user_token_headers,
    )
    body = response.json()
    assert response.status_code == status.HTTP_200_OK and body["status"] == "ready", body
    assert "_amask_" in body["url"] and body["filename"] == "amask_redacted.mp4", body


def test_export_locked_ignores_a_download_reveal(
    client, user_token_headers, normal_user, db_session, _storage
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    set_setting(db_session, "redaction.force_export_redacted", "true")
    db_session.commit()
    _storage["cached"] = True
    body = client.post(
        f"/api/files/{media_file.uuid}/prepare-download",
        params={"mode": "video_original", "redact": "false"},
        headers=user_token_headers,
    ).json()
    assert "_amask_" in body["url"], body


def test_the_burned_in_export_is_refused_while_the_audio_is_masked(
    client, user_token_headers, normal_user, db_session, dispatched
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    response = client.post(
        f"/api/files/{media_file.uuid}/prepare-download",
        params={"mode": "video_subtitles"},
        headers=user_token_headers,
    )
    assert response.status_code == status.HTTP_409_CONFLICT
    dispatched.assert_not_called()

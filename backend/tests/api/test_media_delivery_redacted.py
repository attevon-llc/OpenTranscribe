"""The recording a reader is handed, when their policy masks the audio (#1196 phase 2).

Every route here reads the REAL policy resolver and the real cached spans. Object storage and the
engine are the only stand-ins: whether the masked copy is already in the derived cache, the
presigned URL, and the Celery dispatch. What is asserted is what the reader receives: the
masked object, never the original's key, while the policy asks for it.
"""

from __future__ import annotations

from unittest import mock

import pytest
from fastapi import status

from app.engine_client.errors import EngineUnavailableError
from app.models.speaker import Speaker
from app.services.media.video_processing_service import VideoProcessingService
from app.services.playback.delivery import Delivery
from app.services.system.system_settings_service import set_setting
from tests.fixtures.masked_media_files import make_masked_file
from tests.fixtures.masked_media_files import opt_in_to_audio_masking
from tests.fixtures.masked_media_files import opt_in_to_redaction

pytestmark = pytest.mark.xdist_group("redaction_system_settings")

ORIGINAL_KEY = "media/test/original-amask.mp4"


def _unprobeable(url: str, **_kwargs):
    """No engine here: the file keeps no playback profile and plays directly."""
    raise EngineUnavailableError("not probed in these tests")


@pytest.fixture(autouse=True)
def _storage(monkeypatch):
    """No object storage: the cache bucket exists, and the copy is there only when told."""
    monkeypatch.setattr(VideoProcessingService, "_ensure_cache_bucket_exists", lambda self: None)
    state = {"cached": False}
    monkeypatch.setattr(
        VideoProcessingService, "is_video_cached", lambda self, key: state["cached"]
    )
    monkeypatch.setattr(
        "app.services.storage.minio_service.get_presigned_download_url",
        lambda key, **kw: f"https://cache.invalid/{kw.get('bucket_name')}/{key}",
    )
    # The original's URL comes from playback delivery, which imports the presigner by name.
    for module in ("app.services.storage.minio_service", "app.services.playback.delivery"):
        monkeypatch.setattr(
            f"{module}.get_file_url", lambda key, **kw: f"https://media.invalid/{key}"
        )
    monkeypatch.setattr("app.services.playback.delivery.probe_original", _unprobeable)
    monkeypatch.setattr(
        "app.services.playback.delivery.get_internal_presigned_url",
        lambda key, **kw: f"https://media.invalid/{key}",
    )
    monkeypatch.setattr("app.api.endpoints.files.single_file.env_bool", lambda name: False)
    return state


@pytest.fixture
def dispatched():
    with mock.patch(
        "app.tasks.redaction.redaction_media_task.render_masked_media_task.delay"
    ) as delay:
        yield delay


@pytest.fixture
def no_redis_guard(monkeypatch):
    """The dispatch guard is free: nothing else holds this render."""
    request_redis = mock.MagicMock()
    request_redis.set.return_value = True
    monkeypatch.setattr("app.core.redis.get_request_redis", lambda: request_redis)


HLS_OF_THE_ORIGINAL = "https://engine.invalid/hls/original/main.m3u8"


@pytest.fixture
def delivery_spy(monkeypatch):
    """Playback delivery as every route imports it: every call hands out the ORIGINAL over HLS.

    The masked audio is decided before delivery; if a route ever asked delivery first, a masked
    reader would get this URL (an on-demand HLS session of the unmasked original).
    """
    calls: list[int] = []

    def _resolve(db, media_file, **kw):
        calls.append(media_file.id)
        return Delivery(
            url=HLS_OF_THE_ORIGINAL,
            content_type="application/vnd.apple.mpegurl",
            playback="transcoded",
            delivery="hls",
            mime=None,
            expires_in=kw["ttl_seconds"],
        )

    for module in (
        "app.api.endpoints.files.single_file",
        "app.api.endpoints.clustering.speaker_clusters",
        "app.api.endpoints.files.playback",
    ):
        monkeypatch.setattr(f"{module}.resolve_delivery", _resolve)
    return calls


def _preview(client, headers, db_session, media_file):
    speaker = Speaker(user_id=media_file.user_id, media_file_id=media_file.id, name="SPEAKER_00")
    db_session.add(speaker)
    db_session.commit()
    db_session.refresh(speaker)
    return client.get(
        f"/api/speaker-clusters/speakers/{speaker.uuid}/media-preview", headers=headers
    )


def _file(db_session, owner, **kw):
    return make_masked_file(db_session, owner, storage_path=ORIGINAL_KEY, **kw)


def _opt_in(db_session, user, **extra: str) -> None:
    opt_in_to_audio_masking(db_session, user, **extra)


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


def _prepare_burn_in(client, headers, media_file, monkeypatch) -> tuple[dict, list[str]]:
    from app.api.endpoints.files import media_delivery

    variants: list[str] = []
    monkeypatch.setattr(
        media_delivery,
        "_ensure_prepare_enqueued",
        lambda _file, _user, _mode, variant="": variants.append(variant),
    )
    monkeypatch.setattr(
        "app.services.media.video_processing_service.VideoProcessingService.is_video_cached",
        lambda self, key: False,
    )
    response = client.post(
        f"/api/files/{media_file.uuid}/prepare-download",
        params={"mode": "video_subtitles"},
        headers=headers,
    )
    assert response.status_code == status.HTTP_200_OK, response.text
    return response.json(), variants


def test_the_burned_in_export_of_a_masked_reader_is_rendered_over_the_masked_audio(
    client, user_token_headers, normal_user, db_session, dispatched, monkeypatch
):
    """It used to be refused (409); its worker now renders over the masked copy, keyed apart."""
    from app.services.redaction.config import resolve_effective_config
    from app.services.redaction.export_policy import export_policy_fingerprint

    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    text_only = export_policy_fingerprint(resolve_effective_config(db_session, normal_user.id))

    body, variants = _prepare_burn_in(client, user_token_headers, media_file, monkeypatch)

    assert body["status"] == "processing"
    (variant,) = variants
    assert variant and variant != text_only, "the masked audio must be part of the variant"
    dispatched.assert_not_called()


def test_a_burned_in_export_with_the_original_sound_keeps_the_text_variant(
    client, user_token_headers, normal_user, db_session, dispatched, monkeypatch
):
    """CONTROL: redaction on, audio masking off: the variant is the text policy's alone."""
    from app.services.redaction.config import resolve_effective_config
    from app.services.redaction.export_policy import export_policy_fingerprint

    media_file = _file(db_session, normal_user)
    opt_in_to_redaction(db_session, normal_user)
    text_only = export_policy_fingerprint(resolve_effective_config(db_session, normal_user.id))

    _body, variants = _prepare_burn_in(client, user_token_headers, media_file, monkeypatch)

    assert variants == [text_only] and text_only


def test_a_reader_who_did_not_opt_in_gets_the_playback_route(
    client, user_token_headers, normal_user, db_session, delivery_spy
):
    """The control for the two tests below: delivery_spy is what both routes call."""
    media_file = _file(db_session, normal_user)
    body = _stream(client, user_token_headers, media_file).json()
    assert body["url"] == HLS_OF_THE_ORIGINAL and body["delivery"] == "hls"
    preview = _preview(client, user_token_headers, db_session, media_file).json()
    assert preview["media_url"] == HLS_OF_THE_ORIGINAL and preview["audio_redaction"] == "none"
    assert delivery_spy == [media_file.id, media_file.id]


def test_the_audio_mask_is_decided_before_playback_delivery(
    client, user_token_headers, normal_user, db_session, delivery_spy, _storage
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    _storage["cached"] = True
    body = _stream(client, user_token_headers, media_file).json()
    assert body["playback"] == "redacted" and body["delivery"] == "progressive", body
    assert "_amask_" in body["url"]
    preview = _preview(client, user_token_headers, db_session, media_file).json()
    assert preview["audio_redaction"] == "redacted" and "_amask_" in preview["media_url"]
    assert preview["delivery"] == "progressive" and preview["playback"] == "redacted"
    assert delivery_spy == [], "a masked reader must never reach playback delivery"


def test_a_masked_copy_still_rendering_never_falls_back_to_playback_delivery(
    client, user_token_headers, normal_user, db_session, delivery_spy, dispatched, no_redis_guard
):
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    assert _stream(client, user_token_headers, media_file).status_code == 202
    preview = _preview(client, user_token_headers, db_session, media_file).json()
    assert preview["audio_redaction"] == "preparing" and preview["media_url"] is None
    assert delivery_spy == []


def _open_session(client, headers, media_file):
    return client.post(
        f"/api/files/{media_file.uuid}/playback-session",
        json={"reason": "client_codec"},
        headers=headers,
    )


def test_a_reader_who_did_not_opt_in_can_open_a_playback_session(
    client, user_token_headers, normal_user, db_session, delivery_spy
):
    """The control for the test below: an unmasked reader reaches playback delivery."""
    media_file = _file(db_session, normal_user)
    response = _open_session(client, user_token_headers, media_file)
    assert response.status_code == status.HTTP_200_OK, response.text
    assert response.json()["url"] == HLS_OF_THE_ORIGINAL
    assert delivery_spy == [media_file.id]


@pytest.mark.parametrize("cached", [True, False], ids=["copy ready", "copy rendering"])
def test_a_masked_reader_cannot_open_a_playback_session_of_the_original(
    client, user_token_headers, normal_user, db_session, delivery_spy, _storage, cached, request
):
    """POST /playback-session would hand out an HLS session of the UNMASKED original."""
    if not cached:
        request.getfixturevalue("dispatched")
        request.getfixturevalue("no_redis_guard")
    media_file = _file(db_session, normal_user)
    _opt_in(db_session, normal_user)
    _storage["cached"] = cached
    response = _open_session(client, user_token_headers, media_file)
    assert response.status_code == status.HTTP_409_CONFLICT, response.text
    assert response.json()["detail"]["code"] == "audio_masked"
    assert HLS_OF_THE_ORIGINAL not in response.text
    assert delivery_spy == [], "a masked reader must never reach playback delivery"

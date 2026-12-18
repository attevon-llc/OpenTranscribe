"""Preprocess stores how a browser plays the original, and never encodes anything.

DEFECT THIS CATCHES: preprocess used to queue ``media.create_playback_rendition`` and store an
AAC copy for every undecodable original. Now it stores a profile (a few hundred bytes) and the
engine transcodes on demand, so a probe failure must cost nothing and an encode must never start.
The profile is built from the engine probe the metadata step already made: the original is never
read a second time for it. Needs Postgres.
"""

from __future__ import annotations

import contextlib
import uuid

import pytest

from app.engine_client import media as engine_media
from app.engine_client._gen import engine_pb2 as pb
from app.models.media import MediaFile
from app.tasks.transcription import preprocess

pytestmark = pytest.mark.unit

_AVI = engine_media.probed_media(
    pb.ProbeResponse(
        format_name="avi",
        duration_s=9.0,
        streams=[
            pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_VIDEO, codec="mpeg4", width=64),
            pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_AUDIO, codec="mp3"),
        ],
    )
)


@pytest.fixture
def row(db_session, normal_user) -> MediaFile:
    file_uuid = uuid.uuid4()
    media_file = MediaFile(
        uuid=file_uuid,
        filename="clip.avi",
        title="clip",
        storage_path=f"user_{normal_user.id}/{file_uuid.hex}/clip.avi",
        content_type="video/x-msvideo",
        file_size=1,
        status="processing",
        is_public=False,
        user_id=normal_user.id,
    )
    db_session.add(media_file)
    db_session.commit()
    return media_file


@pytest.fixture
def own_session(monkeypatch, db_session):
    @contextlib.contextmanager
    def _scope():
        yield db_session
        db_session.commit()

    monkeypatch.setattr(preprocess, "session_scope", _scope)


def test_the_probed_route_is_stored_with_the_chosen_track(row, db_session, own_session):
    preprocess._store_playback_profile(row.id, _AVI, 1)

    db_session.refresh(row)
    assert row.playback_profile["route"] == "hls_video"
    assert row.playback_profile["route_no_video"] == "hls_audio"
    assert row.playback_profile["audio_stream_index"] == 1
    assert row.playback_path is None


def test_a_reprocess_replaces_the_stale_profile(row, db_session, own_session):
    row.playback_profile = {"v": 1, "route": "direct"}
    db_session.commit()

    preprocess._store_playback_profile(row.id, _AVI, None)

    db_session.refresh(row)
    assert row.playback_profile["route"] == "hls_video"


def test_a_probe_failure_is_swallowed_and_stores_nothing(row, db_session, own_session):
    """The engine could not read the original: the metadata step hands over no probe."""
    preprocess._store_playback_profile(row.id, None, None)

    db_session.refresh(row)
    assert row.playback_profile is None


def test_preprocess_has_no_encode_path_left():
    assert not hasattr(preprocess, "_dispatch_playback_rendition_if_needed")


def test_the_metadata_probe_is_the_one_the_profile_uses(monkeypatch, fake_media_engine):
    """One engine probe per preprocess: metadata and the playback profile share it."""
    fake_media_engine.probe_reply = pb.ProbeResponse(format_name="avi")
    monkeypatch.setattr(preprocess, "send_progress_notification", lambda *a, **k: None)
    monkeypatch.setattr(
        "app.services.storage.minio_service.get_internal_presigned_url",
        lambda *_a, **_k: "http://m/x",
    )
    monkeypatch.setattr(preprocess, "session_scope", contextlib.nullcontext)
    monkeypatch.setattr(preprocess, "get_refreshed_object", lambda *_a: None)

    probed = preprocess._preprocess_media(
        "user_1/x.avi",
        "/unused.wav",
        1,
        1,
        "video/x-msvideo",
        "t",
        None,
        is_video=True,
        extract_audio=False,
    )

    assert probed is not None and probed.format_name == "avi"
    assert len(fake_media_engine.requests) == 1

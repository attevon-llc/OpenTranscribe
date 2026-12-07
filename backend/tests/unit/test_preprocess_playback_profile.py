"""Preprocess stores how a browser plays the original, and never encodes anything.

DEFECT THIS CATCHES: preprocess used to queue ``media.create_playback_rendition`` and store an
AAC copy for every undecodable original. Now it stores a profile (a few hundred bytes) and the
engine transcodes on demand, so a probe failure must cost nothing and an encode must never start.
Needs Postgres.
"""

from __future__ import annotations

import contextlib
import uuid

import pytest

from app.models.media import MediaFile
from app.services.playback import decision
from app.tasks.transcription import preprocess

pytestmark = pytest.mark.unit

_AVI = decision.MediaProbe(
    formats=frozenset({"avi"}), audio_codec="mp3", video_codec="mpeg4", duration=9.0, width=64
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


def test_the_probed_route_is_stored_with_the_chosen_track(
    row, db_session, own_session, monkeypatch
):
    monkeypatch.setattr("app.services.playback.decision.probe_media", lambda _src: _AVI)

    preprocess._store_playback_profile(row.id, "http://minio/clip.avi", 1)

    db_session.refresh(row)
    assert row.playback_profile["route"] == "hls_video"
    assert row.playback_profile["route_no_video"] == "hls_audio"
    assert row.playback_profile["audio_stream_index"] == 1
    assert row.playback_path is None


def test_a_reprocess_replaces_the_stale_profile(row, db_session, own_session, monkeypatch):
    row.playback_profile = {"v": 1, "route": "direct"}
    db_session.commit()
    monkeypatch.setattr("app.services.playback.decision.probe_media", lambda _src: _AVI)

    preprocess._store_playback_profile(row.id, "http://minio/clip.avi", None)

    db_session.refresh(row)
    assert row.playback_profile["route"] == "hls_video"


def test_a_probe_failure_is_swallowed_and_stores_nothing(row, db_session, own_session, monkeypatch):
    def _fail(_src):
        raise RuntimeError("ffprobe failed")

    monkeypatch.setattr("app.services.playback.decision.probe_media", _fail)

    preprocess._store_playback_profile(row.id, "http://minio/clip.avi", None)

    db_session.refresh(row)
    assert row.playback_profile is None


def test_preprocess_has_no_encode_path_left():
    assert not hasattr(preprocess, "_dispatch_playback_rendition_if_needed")

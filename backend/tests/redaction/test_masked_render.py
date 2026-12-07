"""The render worker: what it asks the engine to silence, and what it stores (#1196 phase 2).

The engine and object storage are the stand-ins; the reader's policy, the cached spans and the
word timings are real. What is asserted is the request the engine receives and the object that
is written, because those are what decide what the reader will hear.
"""

from __future__ import annotations

import contextlib

import pytest

from app.services.redaction import masked_render
from app.services.redaction.export_policy import ExportRedactionNotReadyError
from app.services.system_settings_service import set_setting
from app.services.video_processing_service import VideoProcessingService
from tests.fixtures.masked_media_files import make_masked_file
from tests.fixtures.masked_media_files import opt_in_to_audio_masking

pytestmark = pytest.mark.xdist_group("redaction_system_settings")

WORDS = [
    {"word": "Damn", "start": 1.0, "end": 1.4},
    {"word": "it,", "start": 1.4, "end": 1.6},
    {"word": "call", "start": 2.0, "end": 2.3},
    {"word": "me.", "start": 2.3, "end": 2.6},
]


class _Storage:
    def __init__(self) -> None:
        self.uploads: list[tuple[str, str, str]] = []

    def upload_file(self, *, file_path, bucket_name, object_name, content_type) -> None:
        with open(file_path, "rb") as fh:
            self.uploads.append((object_name, content_type, fh.read().decode()))


@pytest.fixture
def engine(monkeypatch, db_session):
    calls: list[dict] = []
    storage = _Storage()

    @contextlib.contextmanager
    def _scope():
        yield db_session

    def _redact(source, out, **kw):
        calls.append(kw)
        out.write(b"masked-bytes")
        return 12

    monkeypatch.setattr(masked_render, "session_scope", _scope)
    monkeypatch.setattr(masked_render, "redact_media", _redact)
    monkeypatch.setattr(masked_render, "presigned_source", lambda url: url)
    monkeypatch.setattr(masked_render, "get_internal_presigned_url", lambda key: f"internal/{key}")
    monkeypatch.setattr(VideoProcessingService, "_ensure_cache_bucket_exists", lambda self: None)
    monkeypatch.setattr(VideoProcessingService, "is_video_cached", lambda self, key: False)
    monkeypatch.setattr(
        "app.services.minio_bucket_admin.MinIOService.__init__", lambda self, *a, **k: None
    )
    monkeypatch.setattr(VideoProcessingService, "__init__", _service_init(storage), raising=True)
    monkeypatch.setattr(
        "app.services.media_revocation_cache.remove_if_quarantined", lambda *a, **k: False
    )
    return calls, storage


def _service_init(storage):
    def _init(self, minio_service):
        self.minio_service = storage
        self.cache_bucket = "cache"

    return _init


def _file(db_session, owner, **kw):
    return make_masked_file(
        db_session, owner, filename="render.mp4", words=WORDS, start_time=0.5, **kw
    )


def _opt_in(db_session, user, **extra: str) -> None:
    opt_in_to_audio_masking(db_session, user, **extra)


def test_the_engine_is_asked_to_silence_the_padded_word_of_the_chosen_track(
    db_session, sample_user, engine
):
    calls, storage = engine
    media_file = _file(db_session, sample_user, audio_stream_index=1)
    _opt_in(db_session, sample_user, redaction_audio_mask_style="tone")

    copy = masked_render.render_masked_media(media_file.id, sample_user.id, None, [])

    [call] = calls
    assert call["intervals"] == [pytest.approx((1.0 - 0.15, 1.4 + 0.15))]
    assert (call["style"], call["audio_stream_index"], call["copy_video"]) == ("tone", 1, True)
    assert copy is not None and "_amask_" in copy.object_key
    assert storage.uploads == [(copy.object_key, "video/mp4", "masked-bytes")]
    assert copy.download_name == "render_redacted.mp4"


def test_a_scan_that_has_not_finished_renders_nothing(db_session, sample_user, engine):
    calls, storage = engine
    media_file = _file(db_session, sample_user, redaction_status="processing")
    _opt_in(db_session, sample_user)

    with pytest.raises(ExportRedactionNotReadyError):
        masked_render.render_masked_media(media_file.id, sample_user.id, None, [])

    assert calls == [] and storage.uploads == []


def test_a_policy_that_no_longer_masks_audio_renders_nothing(db_session, sample_user, engine):
    calls, _ = engine
    media_file = _file(db_session, sample_user)

    assert masked_render.render_masked_media(media_file.id, sample_user.id, None, []) is None
    assert calls == []


def test_a_reveal_asked_for_at_dispatch_is_narrowed_to_what_the_policy_allows_now(
    db_session, sample_user, engine
):
    calls, _ = engine
    media_file = _file(db_session, sample_user)
    _opt_in(db_session, sample_user)
    set_setting(db_session, "redaction.force_profanity", "true")
    db_session.commit()

    masked_render.render_masked_media(media_file.id, sample_user.id, None, ["profanity"])

    assert len(calls) == 1, "a locked category stays silenced however it was asked for"


def test_export_locked_drops_every_reveal(db_session, sample_user, engine):
    calls, _ = engine
    media_file = _file(db_session, sample_user)
    _opt_in(db_session, sample_user)
    set_setting(db_session, "redaction.force_export_redacted", "true")
    db_session.commit()

    masked_render.render_masked_media(media_file.id, sample_user.id, None, ["profanity"])

    assert len(calls) == 1

"""The render worker: what it asks the engine to silence, and what it stores (#1196 phase 2).

The engine and object storage are the stand-ins; the reader's policy, the cached spans and the
word timings are real. What is asserted is the request the engine receives and the object that
is written, because those are what decide what the reader will hear.
"""

from __future__ import annotations

import contextlib

import pytest

from app.services.media.video_processing_service import VideoProcessingService
from app.services.redaction import masked_render
from app.services.redaction.export_policy import ExportRedactionNotReadyError
from app.services.system.system_settings_service import set_setting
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
        "app.services.storage.minio_bucket_admin.MinIOService.__init__", lambda self, *a, **k: None
    )
    monkeypatch.setattr(VideoProcessingService, "__init__", _service_init(storage), raising=True)
    monkeypatch.setattr(
        "app.services.takedown.media_revocation_cache.remove_if_quarantined", lambda *a, **k: False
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


# ------------------------------------------------------ the burned-in export over masked audio


@pytest.fixture
def burn(engine, monkeypatch, db_session, fake_media_engine):
    """The burned-in export with the real policy and spans; the engine and storage are fakes.

    Every presigned URL the engine is handed names its bucket, so the test can tell the original
    (media bucket) from the reader's masked copy (cache bucket).
    """
    from app.services.captions import video_subtitle_burn
    from app.services.media import video_processing_service as vps

    @contextlib.contextmanager
    def _scope():
        yield db_session

    for module in (video_subtitle_burn, vps):
        monkeypatch.setattr(module, "session_scope", _scope)
    monkeypatch.setattr(
        video_subtitle_burn,
        "get_internal_presigned_url",
        lambda key, expires=3600, bucket_name=None: f"{bucket_name or 'media'}:{key}",
    )
    return fake_media_engine


def _burn(media_file, reader) -> str:
    from app.services.storage.minio_bucket_admin import MinIOService

    # The ``engine`` fixture swaps both constructors for the recording stand-ins.
    service = VideoProcessingService(MinIOService())
    return service.process_video_with_subtitles(
        int(media_file.id), str(media_file.storage_path), redaction_user_id=int(reader.id)
    )


def _mux_source(fake_media_engine) -> str:
    (mux,) = [r for r in fake_media_engine.requests if r.subtitles]
    return str(mux.source.presigned_url)


def test_the_burned_in_export_carries_the_readers_masked_audio_never_the_original(
    db_session, sample_user, engine, burn
):
    """DEFECT: the subtitled video re-encoded the ORIGINAL sound for a reader whose audio is masked."""
    calls, storage = engine
    media_file = _file(db_session, sample_user)
    _opt_in(db_session, sample_user)

    key = _burn(media_file, sample_user)

    source = _mux_source(burn)
    assert source.startswith("cache:derived/") and "_amask_" in source, source
    assert source != f"media:{media_file.storage_path}"
    assert len(calls) == 1, "the masked copy is rendered first"
    masked_copy = storage.uploads[0][0]
    assert source == f"cache:{masked_copy}"
    assert key == storage.uploads[1][0] and key != masked_copy


def test_a_reader_whose_audio_is_not_masked_gets_the_original_sound(
    db_session, sample_user, engine, burn
):
    """CONTROL: no audio mask, no copy: the export reads the original as before."""
    calls, _storage = engine
    media_file = _file(db_session, sample_user)

    _burn(media_file, sample_user)

    assert _mux_source(burn) == f"media:{media_file.storage_path}"
    assert calls == []


def test_a_masked_copy_that_cannot_be_rendered_fails_the_export_rather_than_unmask_it(
    db_session, sample_user, engine, burn, monkeypatch
):
    from app.engine_client.errors import EngineUnavailableError

    def _down(*_a, **_k):
        raise EngineUnavailableError("engine restarting")

    monkeypatch.setattr(masked_render, "redact_media", _down)
    media_file = _file(db_session, sample_user)
    _opt_in(db_session, sample_user)

    with pytest.raises(EngineUnavailableError):
        _burn(media_file, sample_user)

    assert [r for r in burn.requests if r.subtitles] == [], "nothing was muxed"


def test_a_masked_copy_a_takedown_removed_fails_the_export(
    db_session, sample_user, engine, burn, monkeypatch
):
    from app.services.captions.video_subtitle_burn import MaskedAudioUnavailableError

    monkeypatch.setattr(
        "app.services.takedown.media_revocation_cache.remove_if_quarantined", lambda *a, **k: True
    )
    media_file = _file(db_session, sample_user)
    _opt_in(db_session, sample_user)

    with pytest.raises(MaskedAudioUnavailableError):
        _burn(media_file, sample_user)

    assert [r for r in burn.requests if r.subtitles] == []


def test_masked_and_unmasked_burns_of_one_file_never_share_a_cache_object(
    db_session, sample_user, other_user, engine, burn
):
    """Same text policy, audio masked or not: two renders, two keys (the audio is in the key)."""
    from tests.fixtures.masked_media_files import opt_in_to_redaction

    media_file = _file(db_session, sample_user)
    opt_in_to_redaction(db_session, other_user)
    _opt_in(db_session, sample_user)

    plain = _burn(media_file, other_user)
    masked = _burn(media_file, sample_user)

    assert plain != masked

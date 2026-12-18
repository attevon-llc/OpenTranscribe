"""``audio_processor.write_wav``: the engine decodes, the file's fault keeps its sentence.

Against the fake ``Media`` service (``fixtures/fake_media_engine.py``); the engine's own tests
prove the WAV it writes (``ot-engine-audio/tests/ffmpeg_export.rs``).
"""

from __future__ import annotations

import pytest

from app.engine_client import errors
from app.engine_client import media
from app.engine_client._gen import engine_pb2 as pb
from app.services.transcription.error_categorization_service import CORRUPTED_MEDIA_MESSAGE
from app.services.transcription.error_categorization_service import NO_AUDIO_TRACKS_MESSAGE
from app.tasks.transcription import audio_processor

pytestmark = pytest.mark.unit


def test_the_wav_is_the_engines_render_written_to_the_path(fake_media_engine, tmp_path):
    out = tmp_path / "audio.wav"

    audio_processor.write_wav("presigned-url", str(out), audio_stream_index=1)

    assert out.read_bytes() == fake_media_engine.rendition
    request = fake_media_engine.requests[0]
    assert request.kind == pb.RENDER_KIND_WAV_16K_MONO
    assert request.audio_stream_index == 1
    assert request.source.presigned_url == "presigned-url"


def test_no_track_given_asks_for_the_first(fake_media_engine, tmp_path):
    audio_processor.write_wav("presigned-url", str(tmp_path / "a.wav"))

    assert not fake_media_engine.requests[0].HasField("audio_stream_index")


@pytest.mark.parametrize(
    ("reason", "sentence"),
    [
        ("NO_AUDIO_TRACK", NO_AUDIO_TRACKS_MESSAGE),
        ("MEDIA_UNREADABLE", CORRUPTED_MEDIA_MESSAGE),
    ],
)
def test_a_file_the_engine_cannot_decode_raises_its_fixed_sentence_and_nothing_else(
    fake_media_engine, tmp_path, reason, sentence
):
    fake_media_engine.failure = errors.engine_error_for(
        "INVALID_ARGUMENT", reason, "decode failed for /scratch/secret/file.mp4"
    )

    with pytest.raises(ValueError) as excinfo:
        audio_processor.write_wav("presigned-url", str(tmp_path / "a.wav"))

    assert str(excinfo.value) == sentence
    assert "/scratch" not in str(excinfo.value)


def test_an_engine_that_is_busy_is_not_the_files_fault(fake_media_engine, tmp_path):
    fake_media_engine.failure = errors.engine_error_for("RESOURCE_EXHAUSTED")

    with pytest.raises(errors.EngineBusyError):
        audio_processor.write_wav("presigned-url", str(tmp_path / "a.wav"))


def test_no_engine_raises_the_unavailable_error(monkeypatch, tmp_path):
    monkeypatch.setattr(media, "engine_registered", lambda: False)

    with pytest.raises(media.MediaUnavailableError):
        audio_processor.write_wav("presigned-url", str(tmp_path / "a.wav"))

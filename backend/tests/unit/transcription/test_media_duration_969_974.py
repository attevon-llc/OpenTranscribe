"""The recording's true media duration, end to end (issues #969 and #974).

Two compounding defects made ``MediaFile.duration`` — and therefore the
``CompletionContext.audio_duration_s`` the transcription-complete hook receives —
report the transcript's speech extent instead of the recording's length:

* #974: an audio upload never got a container duration, because the metadata step read tags
  by exact key. The engine's probe (``Media.Probe``, ffprobe in its sandboxed child) now gives
  every container's declared length, and preprocess stores it.
* #969: completion then overwrote whatever duration there was with the last segment's
  end, discarding any trailing silence.

The probe's answer is built here from the reply message (``engine_client.media.probed_media``
is the real mapping); that the engine reads real containers (a pipe that hides an MP3's length
is read again over a seekable copy) is proven by ``ot-engine-audio/tests/ffmpeg_probe.rs``.
"""

from __future__ import annotations

import json
import uuid as uuid_module
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from app.core.enums import FileStatus
from app.engine_client import media as engine_media
from app.engine_client._gen import engine_pb2 as pb
from app.models.media import MediaFile
from app.tasks.transcription.hooks import clear_hooks
from app.tasks.transcription.hooks import register_transcription_complete
from app.tasks.transcription.postprocess import _fire_completion_metering
from app.tasks.transcription.preprocess import _extract_metadata_best_effort
from app.tasks.transcription.storage import update_media_file_transcription_status

FIXTURES = Path(__file__).resolve().parent.parent.parent / "fixtures" / "media"
PAD_S = 1.5
PADDED_AUDIO_S = 11.5  # the 10.0 s speech clip + PAD_S of silence
PADDED_VIDEO_S = 6.5  # the 5.0 s video + PAD_S of frozen frame and silence

_PREPROCESS = "app.tasks.transcription.preprocess"


#: What the engine's probe answers for each container: its format name and codec.
_CONTAINERS = {
    "wav": ("wav", "pcm_s16le"),
    "ogg": ("ogg", "opus"),
    "mp3": ("mp3", "mp3"),
    "flac": ("flac", "flac"),
    "mp4": ("mov,mp4,m4a,3gp,3g2,mj2", "aac"),
}


def _probed(kind: str, duration_s: float | None) -> engine_media.ProbedMedia:
    format_name, codec = _CONTAINERS[kind]
    reply = pb.ProbeResponse(
        format_name=format_name,
        streams=[pb.MediaStream(kind=pb.MEDIA_STREAM_KIND_AUDIO, codec=codec, channels=1)],
    )
    if duration_s is not None:
        reply.duration_s = duration_s
    return engine_media.probed_media(reply)


@pytest.fixture
def transcript_segments() -> list[dict[str, Any]]:
    """The committed 2-speaker transcript; its speech ends at 9.96 s."""
    data = json.loads((FIXTURES / "sample_transcript.json").read_text())
    segments: list[dict[str, Any]] = data["segments"]
    return segments


@contextmanager
def _yield_session(db):
    yield db


@pytest.fixture
def media_row(db_session, normal_user):
    """Build a fresh upload row (duration unknown, as upload.py creates it)."""

    def _make(filename: str, content_type: str) -> MediaFile:
        mf = MediaFile(
            uuid=uuid_module.uuid4(),
            user_id=normal_user.id,
            filename=filename,
            storage_path=f"user_{normal_user.id}/{filename}",
            file_size=1,
            content_type=content_type,
            status=FileStatus.PROCESSING,
            duration=None,
        )
        db_session.add(mf)
        db_session.commit()
        db_session.refresh(mf)
        return mf

    return _make


def _run_preprocess_metadata(db_session, mf: MediaFile, probed: engine_media.ProbedMedia) -> None:
    """Run the real preprocess metadata step against what the engine's probe answered."""
    with (
        patch(f"{_PREPROCESS}.session_scope", lambda: _yield_session(db_session)),
        patch(f"{_PREPROCESS}.probe_source", return_value=probed),
    ):
        _extract_metadata_best_effort(int(mf.id), str(mf.content_type), "presigned-url", None)
    db_session.refresh(mf)


@pytest.fixture
def captured_hooks():
    clear_hooks()
    captured: list[Any] = []
    register_transcription_complete(captured.append)
    yield captured
    clear_hooks()


# --- #974: every container's declared length reaches the file row ----------------------------


@pytest.mark.parametrize(
    ("kind", "content_type", "expected"),
    [
        ("wav", "audio/wav", PADDED_AUDIO_S),
        ("ogg", "audio/ogg", PADDED_AUDIO_S),
        ("mp3", "audio/mpeg", PADDED_AUDIO_S),
        ("flac", "audio/flac", PADDED_AUDIO_S),
        ("mp4", "video/mp4", PADDED_VIDEO_S),
    ],
)
def test_preprocess_stores_the_container_duration(
    db_session, media_row, kind, content_type, expected
):
    """The real preprocess metadata step writes the probed media length for every container."""
    mf = media_row(f"padded.{kind}", content_type)

    _run_preprocess_metadata(db_session, mf, _probed(kind, expected))

    assert mf.duration == pytest.approx(expected)
    assert mf.metadata_important["Duration"] == pytest.approx(expected)


def test_a_probe_without_a_duration_leaves_the_duration_unknown(db_session, media_row):
    mf = media_row("hidden.mp3", "audio/mpeg")

    _run_preprocess_metadata(db_session, mf, _probed("mp3", None))

    assert mf.duration is None


# --- #969: completion must not overwrite the media duration -------------------------


@pytest.mark.parametrize(
    ("kind", "content_type", "expected"),
    [("wav", "audio/wav", PADDED_AUDIO_S), ("mp4", "video/mp4", PADDED_VIDEO_S)],
)
def test_completion_hook_receives_the_media_duration_not_the_speech_extent(
    db_session, media_row, transcript_segments, captured_hooks, kind, content_type, expected
):
    """Preprocess -> completion -> hook: trailing silence is still counted."""
    # The speech that fits in the unpadded source clip.
    segments = [s for s in transcript_segments if s["end"] <= expected - PAD_S]
    assert segments, "precondition: some speech falls inside the source clip"
    speech_extent = max(s["end"] for s in segments)
    assert speech_extent < expected - 1.0, "precondition: the recording ends in silence"
    mf = media_row(f"padded.{kind}", content_type)
    _run_preprocess_metadata(db_session, mf, _probed(kind, expected))
    probed = float(mf.duration)

    update_media_file_transcription_status(db_session, int(mf.id), segments)
    db_session.refresh(mf)
    _fire_completion_metering(db_session, int(mf.id), run_id="run-969", provider="local")

    assert mf.status == FileStatus.COMPLETED
    assert mf.duration == pytest.approx(probed), "completion overwrote the media duration"
    assert len(captured_hooks) == 1
    assert captured_hooks[0].audio_duration_s == pytest.approx(expected, abs=0.1)
    assert captured_hooks[0].run_id == "run-969"


def test_speech_extent_is_only_a_last_resort_when_no_duration_is_known(
    db_session, media_row, transcript_segments, captured_hooks
):
    mf = media_row("unprobed.wav", "audio/wav")
    assert mf.duration is None

    update_media_file_transcription_status(db_session, int(mf.id), transcript_segments)
    db_session.refresh(mf)
    _fire_completion_metering(db_session, int(mf.id), run_id="run-fallback", provider="local")

    assert mf.duration == pytest.approx(max(s["end"] for s in transcript_segments))
    assert captured_hooks[0].audio_duration_s == pytest.approx(mf.duration)

"""The redact client: request shape, the engine's errors mapped to the documented exceptions."""

from __future__ import annotations

import io
from types import SimpleNamespace

import pytest

from app.engine_client import media_redact
from app.engine_client.errors import EngineFeatureMissingError
from app.engine_client.errors import EngineInternalError
from app.engine_client.errors import EngineMediaError
from app.engine_client.media import MediaUnavailableError


@pytest.fixture
def engine(monkeypatch):
    e = SimpleNamespace(required=[], requests=[], timeouts=[], raises=None, written=b"abc")

    class _Client:
        def media_redact(self, request, timeout_s):
            e.requests.append(request)
            e.timeouts.append(timeout_s)
            if e.raises:
                raise e.raises
            return iter([e.written])

    monkeypatch.setattr(media_redact, "require", e.required.append)
    monkeypatch.setattr(media_redact, "get_client", lambda: _Client())

    def write_chunks(chunks, out, *, what):
        data = b"".join(chunks)
        out.write(data)
        return len(data)

    monkeypatch.setattr(media_redact, "write_chunks", write_chunks)
    return e


def _call(
    *,
    style: str = "mute",
    audio_stream_index: int | None = None,
    copy_video: bool = False,
):
    out = io.BytesIO()
    size = media_redact.redact_media(
        media_redact.pb.Source(),
        out,
        intervals=[(1.0, 2.5), (4.0, 5.0)],
        style=style,
        audio_stream_index=audio_stream_index,
        copy_video=copy_video,
        bitrate_kbps=96,
        timeout_s=30.0,
    )
    return size, out


def test_the_copy_is_written_and_its_size_returned(engine):
    size, out = _call()

    assert size == 3 and out.getvalue() == b"abc"
    assert engine.required == [media_redact.FEATURE_REDACT]
    assert engine.timeouts == [30.0]


def test_the_request_carries_intervals_style_and_bitrate(engine):
    _call(style="tone", copy_video=True, audio_stream_index=2)

    req = engine.requests[0]
    assert [(s.start_s, s.end_s) for s in req.intervals] == [(1.0, 2.5), (4.0, 5.0)]
    assert req.style == media_redact.pb.REDACT_STYLE_TONE
    assert (req.bitrate_kbps, req.copy_video, req.audio_stream_index) == (96, True, 2)


def test_no_audio_stream_index_leaves_the_field_unset(engine):
    _call()

    assert not engine.requests[0].HasField("audio_stream_index")


def test_an_unknown_style_is_a_key_error_before_any_call(engine):
    with pytest.raises(KeyError):
        _call(style="beep")

    assert engine.requests == []


def test_a_missing_feature_becomes_media_unavailable_with_its_status(engine):
    engine.raises = EngineFeatureMissingError("no redact", status="FAILED_PRECONDITION", reason="X")

    with pytest.raises(MediaUnavailableError) as caught:
        _call()

    assert caught.value.status == "FAILED_PRECONDITION"


@pytest.mark.parametrize("error", [EngineMediaError("bad file"), EngineInternalError("digest")])
def test_other_engine_errors_pass_through_unchanged(engine, error):
    engine.raises = error

    with pytest.raises(type(error)) as caught:
        _call()

    assert caught.value is error


def test_an_engine_that_does_not_serve_the_feature_is_refused_up_front(engine, monkeypatch):
    def refuse(_feature):
        raise MediaUnavailableError("no engine", status="FAILED_PRECONDITION")

    monkeypatch.setattr(media_redact, "require", refuse)

    with pytest.raises(MediaUnavailableError):
        _call()

    assert engine.requests == []

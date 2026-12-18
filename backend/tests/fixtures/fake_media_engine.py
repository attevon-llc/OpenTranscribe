"""A fake engine ``MediaService``: the client surface of ``engine_client.media``, no ffmpeg.

Probes, thumbnails, WAVs, audio exports, subtitle muxes, stitches and waveforms run in the
engine's sandboxed ffmpeg child (DR-4); the backend reaches them through
``app.engine_client.media``, which asks the process's ``EngineClient`` for capacity and the calls.
:class:`FakeMediaEngine` answers that same surface, so a test still exercises the real request
building, digest check and reply mapping in ``engine_client.media`` and the real callers. It is a
test fixture only; production code has no fake path.

That the real child draws the frame v0.7.0 drew and refuses a broken file with the same
sentence is proven by the engine's own tests against the pinned ffmpeg
(``engine/crates/ot-engine-audio/tests/ffmpeg_thumbnail.rs`` and ``ffmpeg_probe.rs``).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from dataclasses import dataclass
from dataclasses import field

import pytest

from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb

#: A tiny but real WebP header, enough for magic-byte checks.
FAKE_WEBP = b"RIFF\x1a\x00\x00\x00WEBPVP8 fake-frame"


@dataclass
class FakeMediaEngine:
    """Scripted answers of the ``MediaService``.

    Attributes:
        features: What ``capacity`` advertises.
        probe_reply: What ``Probe`` answers.
        webp: What ``Thumbnail`` answers (empty: the media has no frame).
        rendition: The bytes ``Render`` and ``Stitch`` stream (a WAV, an export, a mux, a stitch).
        export_extension: The extension a ``Render`` stream's last chunk names (an audio export).
        export_content_type: The MIME type that chunk names.
        waveform_reply: What ``Waveform`` answers.
        failure: Raised by every media call when set (an engine refusal).
        requests: Every request, in order.
    """

    features: set[str] = field(
        default_factory=lambda: {
            "media.probe",
            "media.thumbnail",
            "media.wav",
            "media.stitch",
            "media.waveform",
            "media.audio_export",
            "media.audio_export.flac",
            "media.subtitle_mux",
        }
    )
    probe_reply: pb.ProbeResponse = field(default_factory=pb.ProbeResponse)
    webp: bytes = FAKE_WEBP
    rendition: bytes = b"\x00\x00\x00\x20ftypM4A fake rendition bytes"
    export_extension: str = "m4a"
    export_content_type: str = "audio/mp4"
    waveform_reply: pb.WaveformResponse = field(default_factory=pb.WaveformResponse)
    failure: errors.EngineError | None = None
    requests: list[object] = field(default_factory=list)

    def capacity(self) -> frozenset[str]:
        return frozenset(self.features)

    def _record(self, request: object) -> None:
        self.requests.append(request)
        if self.failure is not None:
            raise self.failure

    def media_probe(self, request: pb.ProbeRequest, *, timeout_s: float) -> pb.ProbeResponse:
        self._record(request)
        return self.probe_reply

    def media_thumbnail(
        self, request: pb.ThumbnailRequest, *, timeout_s: float
    ) -> pb.ThumbnailResponse:
        self._record(request)
        return pb.ThumbnailResponse(webp=self.webp)

    def media_waveform(
        self, request: pb.WaveformRequest, *, timeout_s: float
    ) -> pb.WaveformResponse:
        self._record(request)
        return self.waveform_reply

    def media_stitch(
        self, request: pb.StitchRequest, *, timeout_s: float
    ) -> Iterator[pb.StitchResponse]:
        self._record(request)
        return self._chunks(pb.StitchResponse)

    def media_render(
        self, request: pb.RenderRequest, *, timeout_s: float
    ) -> Iterator[pb.RenderResponse]:
        self._record(request)
        return self._chunks(
            pb.RenderResponse,
            extension=self.export_extension,
            content_type=self.export_content_type,
        )

    def _chunks[Chunk: pb.RenderResponse | pb.StitchResponse](
        self, chunk: type[Chunk], **last_fields: str
    ) -> Iterator[Chunk]:
        data = self.rendition
        half = len(data) // 2
        return iter(
            [
                chunk(data=data[:half]),
                chunk(data=data[half:]),
                chunk(
                    last=True,
                    bytes=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    **last_fields,
                ),
            ]
        )


def install_fake_media_engine(
    monkeypatch: pytest.MonkeyPatch, engine: FakeMediaEngine | None = None
) -> FakeMediaEngine:
    """Point ``engine_client.media`` at ``engine`` (a new default one when omitted)."""
    from app.engine_client import media as media_client

    engine = engine or FakeMediaEngine()
    monkeypatch.setattr(media_client, "engine_registered", lambda: True)
    monkeypatch.setattr(media_client, "get_client", lambda: engine)
    return engine


@pytest.fixture
def fake_media_engine(monkeypatch: pytest.MonkeyPatch) -> FakeMediaEngine:
    """An engine serving probe, thumbnail and rendition with scripted answers."""
    return install_fake_media_engine(monkeypatch)

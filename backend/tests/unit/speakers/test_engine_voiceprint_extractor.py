"""The voiceprint stage's extractor is ``ot-engine`` ``Embed`` (plan Wave E §7.3 item 2).

It sends the stored object's key (the engine reads object storage; nothing is downloaded or
transcoded), at ``INTERACTIVE`` priority, with the §1.4 windows per speaker, and returns
256-d community-1 vectors stamped ``backend="ot-engine"`` with the engine's fingerprint.
"""

from __future__ import annotations

import pytest
from fixtures.engine_object_source import PresignCalls

from app.engine_client import embed as embed_mod
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.services.speakers.voiceprint_extractor import AudioSource
from app.services.speakers.voiceprint_extractor import SpeakerTurn
from app.services.speakers.voiceprint_extractor import get_voiceprint_extractor

pytestmark = pytest.mark.unit

_REV = "avencera/speakrs-models@67f963b6a1d94fcd4678948237b3cc8bd69bf1d8"
_UNIT = [1.0] + [0.0] * 255


class _Engine:
    def __init__(self):
        self.requests: list[pb.EmbedRequest] = []
        self.error: errors.EngineError | None = None

    def embed(self, request, *, timeout_s):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return pb.EmbedResponse(
            vectors=[
                pb.EmbedVector(item_id=i.item_id, vector=_UNIT, quality=0.8, windows_used=1)
                for i in request.items
                if i.item_id != "mumbles"
            ],
            provenance=pb.Provenance(
                diarization_provider="ot-engine/speakrs",
                diarization_model=_REV,
                engine_version="0.8.0",
                embedding_math="fp32",
            ),
        )


@pytest.fixture
def engine(monkeypatch):
    fake = _Engine()
    monkeypatch.setattr(embed_mod, "get_client", lambda: fake)
    return fake


_SOURCE = AudioSource(bucket="media", key="user_1/abc/file.mp4", audio_stream_index=1)


def test_the_engine_gets_the_object_key_interactive_priority_and_the_window_rule(engine):
    turns = [
        # Speaker 7: two adjacent turns merge into one 0-6 s window; a 0.2 s blip is dropped.
        SpeakerTurn("7", 0.0, 3.0),
        SpeakerTurn("7", 3.2, 6.0),
        SpeakerTurn("7", 20.0, 20.2),
        # Speaker 9: six stretches, only the five longest are sent.
        *(SpeakerTurn("9", 30.0 + 10 * i, 31.0 + 10 * i + i) for i in range(6)),
    ]

    voiceprints = get_voiceprint_extractor().extract(_SOURCE, turns)

    (request,) = engine.requests
    assert request.source.presigned_url == PresignCalls.url("media", _SOURCE.key)
    assert request.audio_stream_index == 1
    assert request.priority == pb.PRIORITY_INTERACTIVE
    windows = {i.item_id: [(w.start_s, w.end_s) for w in i.windows] for i in request.items}
    assert windows["7"] == [(0.0, 6.0)]
    assert len(windows["9"]) == 5 and (30.0, 31.0) not in windows["9"]
    assert voiceprints.dims == 256 and voiceprints.backend == "ot-engine"
    assert voiceprints.model == _REV and voiceprints.fingerprint is not None
    assert voiceprints.fingerprint.model_revision == _REV
    assert set(voiceprints.vectors) == {"7", "9"} and len(voiceprints.vectors["7"]) == 256


def test_a_speaker_without_usable_speech_gets_no_vector(engine):
    turns = [SpeakerTurn("7", 0.0, 4.0), SpeakerTurn("mumbles", 5.0, 9.0)]
    voiceprints = get_voiceprint_extractor().extract(_SOURCE, turns)
    assert set(voiceprints.vectors) == {"7"}


def test_no_usable_window_makes_no_engine_call(engine):
    voiceprints = get_voiceprint_extractor().extract(_SOURCE, [SpeakerTurn("7", 0.0, 0.1)])
    assert engine.requests == [] and voiceprints.vectors == {}
    assert voiceprints.fingerprint is None


def test_an_engine_failure_is_raised_typed(engine):
    engine.error = errors.engine_error_for("RESOURCE_EXHAUSTED", retry_after_ms=2000)
    with pytest.raises(errors.EngineBusyError) as raised:
        get_voiceprint_extractor().extract(_SOURCE, [SpeakerTurn("7", 0.0, 4.0)])
    assert raised.value.retry_after_s == pytest.approx(2.0)

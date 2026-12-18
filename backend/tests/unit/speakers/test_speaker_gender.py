"""Speaker gender through the engine (RF-R3): ``services/speaker_gender`` and the task seam.

No database: the engine is the in-process fake on a real gRPC channel, and the task's DB-facing
helpers are stubbed. The DB-backed behaviour of the same code (the stored columns, the privacy
gates against real policy rows) is in ``test_speaker_attribute_*`` and
``test_gender_policy_enforcement.py``.
"""

from __future__ import annotations

from datetime import UTC
from datetime import datetime
from types import SimpleNamespace

import pytest
from fixtures.engine_object_source import PresignCalls
from redis.exceptions import RedisError

from app.engine_client import client as engine_client
from app.engine_client import embed as embed_mod
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.embed import Priority
from app.services.speakers import speaker_gender
from app.services.speakers.speaker_gender import GenderVerdict
from app.services.speakers.speaker_gender import classify_speakers
from app.services.speakers.speaker_gender import store_verdicts
from app.tasks.speakers import speaker_attribute_task as sat
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit


@pytest.fixture
def engine(monkeypatch):
    fake = FakeEngine()
    server, target = serve(fake)
    client = engine_client.EngineClient(target, headers=lambda: {"Authorization": "Bearer abc"})
    monkeypatch.setattr(embed_mod, "get_client", lambda: client)
    yield fake
    client.close()
    server.stop(0)


def _reply(*vectors: pb.EmbedVector) -> pb.EmbedResponse:
    return pb.EmbedResponse(vectors=list(vectors), provenance=pb.Provenance(engine_version="0.8.0"))


def _vector(item_id: str, label: str | None, confidence: float = 0.9, windows: int = 2):
    vec = pb.EmbedVector(item_id=item_id, vector=[1.0], windows_used=windows)
    if label is not None:
        vec.gender.CopyFrom(pb.Gender(label=label, confidence=confidence, windows=windows))
    return vec


def _call(segments, **kw):
    args = {
        "bucket": "media",
        "key": "u/1/f.wav",
        "audio_stream_index": 1,
        "segments": segments,
        "priority": Priority.BACKFILL,
        "job_id": "j",
    }
    args.update(kw)
    return classify_speakers(**args)


SEGMENTS = [(7, 0.0, 4.0), (7, 4.2, 9.0), (8, 20.0, 26.0), (9, 30.0, 30.2)]


def test_one_embed_call_carries_the_selected_windows_per_speaker_and_asks_for_gender(engine):
    engine.embed_script = lambda r, c: _reply(_vector("7", "male"), _vector("8", "female", 0.6))

    verdicts = _call(SEGMENTS)

    (request,) = engine.embed_requests
    assert request.request_gender and "embed.gender" in request.required_features
    assert (
        request.source.presigned_url == PresignCalls.url("media", "u/1/f.wav")
        and request.audio_stream_index == 1
    )
    assert request.priority == pb.PRIORITY_BACKFILL
    windows = {i.item_id: [(w.start_s, w.end_s) for w in i.windows] for i in request.items}
    assert windows == {"7": [(0.0, 9.0)], "8": [(20.0, 26.0)]}, (
        "adjacent segments merge, and a 0.2 s speaker has no window worth sending"
    )
    assert verdicts == {
        7: GenderVerdict("male", 0.9),
        8: GenderVerdict("female", 0.6),
    }


def test_a_speaker_the_engine_did_not_classify_has_no_verdict(engine):
    engine.embed_script = lambda r, c: _reply(_vector("7", None), _vector("8", "female"))
    assert set(_call(SEGMENTS)) == {8}


def test_a_label_the_engine_should_never_send_is_dropped_not_stored(engine, caplog):
    engine.embed_script = lambda r, c: _reply(_vector("7", "unknown"), _vector("8", "male"))
    with caplog.at_level("WARNING", logger=speaker_gender.logger.name):
        verdicts = _call(SEGMENTS)
    assert set(verdicts) == {8}
    assert any("unknown" in r.getMessage() and "7" in r.getMessage() for r in caplog.records)


def test_no_window_means_no_engine_call(engine):
    assert _call([(9, 30.0, 30.2)]) == {}
    assert engine.embed_requests == []


def test_an_engine_without_the_gender_feature_is_refused_before_anything_is_sent(engine):
    engine.features = [f for f in engine.features if f != "embed.gender"]
    with pytest.raises(errors.EngineFeatureMissingError):
        _call(SEGMENTS)
    assert engine.embed_requests == []


def _speaker(speaker_id: int, **kw):
    base = {
        "id": speaker_id,
        "predicted_gender": None,
        "predicted_age_range": "30s",
        "attribute_confidence": None,
        "attributes_predicted_at": None,
    }
    return SimpleNamespace(**{**base, **kw})


def test_store_verdicts_writes_label_and_rounded_confidence_and_stamps_everyone():
    classified, unclassified = _speaker(1), _speaker(2, predicted_gender="male")
    now = datetime(2026, 1, 1, tzinfo=UTC)

    stored = store_verdicts(
        [classified, unclassified], {1: GenderVerdict("female", 0.87654)}, now=now
    )

    assert stored == 1
    assert classified.predicted_gender == "female"
    assert classified.attribute_confidence == {"gender": 0.877}
    assert classified.predicted_age_range is None
    assert classified.attributes_predicted_at is now
    assert unclassified.predicted_gender == "male", "the task path never blanks an earlier verdict"
    assert unclassified.attributes_predicted_at is now, "attempted speakers are not retried forever"


def test_store_verdicts_for_the_migration_clears_what_it_could_not_classify():
    speaker = _speaker(2, predicted_gender="male", attribute_confidence={"gender": 0.7})
    now = datetime(2026, 1, 1, tzinfo=UTC)

    assert store_verdicts([speaker], {}, now=now, clear_unclassified=True) == 0

    assert speaker.predicted_gender is None
    assert speaker.attribute_confidence == {"gender": 0.0}
    assert speaker.attributes_predicted_at is now


# ------------------------------------------------------------------ the task's engine seam


@pytest.fixture
def stubbed_task(monkeypatch):
    """The outer task with every DB- and Redis-facing helper stubbed; its status rows recorded."""
    statuses: list[str] = []
    monkeypatch.setattr("app.tasks.holds.hold_skip.file_is_frozen", lambda **kw: False)
    monkeypatch.setattr(sat, "_resolve_file_id_for_tracking", lambda uuid: None)
    monkeypatch.setattr(sat, "_attributes_already_predicted", lambda uuid: False)
    monkeypatch.setattr(sat, "_is_speaker_attribute_detection_enabled", lambda uid: True)
    monkeypatch.setattr(sat, "_gender_gate", lambda uid, uuid: None)
    monkeypatch.setattr(sat, "_dispatch_llm_speaker_identification", lambda uuid: None)
    monkeypatch.setattr(sat, "_update_attr_task", lambda tid, status, **kw: statuses.append(status))
    monkeypatch.setattr(
        sat,
        "_load_detection_inputs",
        lambda uuid: {
            "file_id": 1,
            "storage_path": "u/1/f.wav",
            "audio_stream_index": None,
            "speaker_ids": [7],
            "speaker_segments": {7: [{"start": 0.0, "end": 5.0}]},
            "segment_count": 1,
        },
    )

    def no_redis():
        raise RedisError("down")

    monkeypatch.setattr("app.core.redis.get_redis", no_redis)
    return statuses


def test_a_busy_engine_requeues_the_task_until_the_retry_budget_is_spent(stubbed_task, monkeypatch):
    calls = {"n": 0}

    def busy(**kwargs):
        calls["n"] += 1
        raise errors.EngineBusyError("queue full", status="RESOURCE_EXHAUSTED", retry_after_s=0.0)

    monkeypatch.setattr(sat, "classify_speakers", busy)
    monkeypatch.setattr(sat.detect_speaker_attributes_task, "max_retries", 2)

    result = sat.detect_speaker_attributes_task.apply(args=["file-uuid", 1]).get()

    assert result == {"status": "error", "reason": "engine_busy"}
    assert calls["n"] == 3, "the first attempt plus two retries"
    assert stubbed_task[-1] == "failed"


def test_the_engine_is_asked_at_interactive_priority_for_the_files_own_recording(
    stubbed_task, monkeypatch
):
    seen: dict = {}

    def fake(**kwargs):
        seen.update(kwargs)
        raise errors.EngineMediaError("bad media", status="INVALID_ARGUMENT")

    monkeypatch.setattr(sat, "classify_speakers", fake)

    result = sat._detect_speaker_attributes("file-uuid", 1, "task-1")

    assert result["status"] == "error" and "bad media" in result["message"]
    assert seen["key"] == "u/1/f.wav"
    assert seen["priority"] is Priority.INTERACTIVE
    assert list(seen["segments"]) == [(7, 0.0, 5.0)]

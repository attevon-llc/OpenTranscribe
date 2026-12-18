"""Re-aligning an edited segment (E-2 part 2): engine call, decision, task, dispatch.

The engine is the in-process fake over a real gRPC channel (``_engine_fakes``); nothing
here touches a database (the one SQL statement is in ``test_segment_realign_db.py``).
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fixtures.engine_object_source import PresignCalls

from app.api.endpoints.files import crud
from app.core.config import settings
from app.engine_client import align as engine_align
from app.engine_client import client as engine_client
from app.engine_client import errors
from app.engine_client._gen import engine_pb2 as pb
from app.services.redaction.spans import strict_word_offsets
from app.services.transcripts.transcript_realign import realign as realign_mod
from app.services.transcripts.transcript_realign.repository import Target
from app.tasks.transcripts import segment_realign_task as task_mod
from tests.unit.support._engine_fakes import FakeEngine
from tests.unit.support._engine_fakes import serve

pytestmark = pytest.mark.unit

TEXT = "Call Dana now"


def _target(**kw: Any) -> Target:
    base = {
        "segment_id": 7,
        "text": TEXT,
        "start_s": 10.0,
        "end_s": 12.0,
        "words_cleared": True,
        "storage_path": "user_1/file.wav",
        "audio_stream_index": None,
        "language": "en",
    }
    return Target(**{**base, **kw})


def _words(*triples: tuple[str, float, float]) -> list[engine_align.AlignedWord]:
    return [engine_align.AlignedWord(*t) for t in triples]


GOOD = _words(("Call", 10.0, 10.5), ("Dana", 10.6, 11.2), ("now", 11.3, 11.9))


def test_the_engine_call_carries_the_span_text_language_and_stream(monkeypatch):
    engine = FakeEngine()
    engine.align_script = lambda request, context: pb.AlignResponse(
        words=[pb.Word(word="Call", start_s=10.0, end_s=10.5)],
        provenance=pb.Provenance(word_timing="ctc-align:m@r"),
    )
    server, target = serve(engine)
    client = engine_client.EngineClient(target, headers=dict)
    monkeypatch.setattr(engine_align, "get_client", lambda: client)
    try:
        words, timing = engine_align.align_span(
            key="k.wav",
            audio_stream_index=2,
            start_s=10.0,
            end_s=12.0,
            text="Call",
            language="en",
            deadline_s=5,
        )
    finally:
        client.close()
        server.stop(0)
    sent = engine.align_requests[0]
    assert (sent.span.start_s, sent.span.end_s, sent.text, sent.language) == (
        10.0,
        12.0,
        "Call",
        "en",
    )
    assert (
        sent.source.presigned_url == PresignCalls.url(settings.MEDIA_BUCKET_NAME, "k.wav")
        and sent.audio_stream_index == 2
    )
    assert list(sent.required_features) == ["media.align"]
    assert words == [engine_align.AlignedWord("Call", 10.0, 10.5)]
    assert timing == "ctc-align:m@r"


def test_an_engine_without_media_align_is_refused_before_anything_is_sent(monkeypatch):
    engine = FakeEngine()
    engine.features = [f for f in engine.features if f != "media.align"]
    server, target = serve(engine)
    client = engine_client.EngineClient(target, headers=dict)
    monkeypatch.setattr(engine_align, "get_client", lambda: client)
    try:
        with pytest.raises(errors.EngineFeatureMissingError):
            engine_align.align_span(
                key="k",
                audio_stream_index=None,
                start_s=0,
                end_s=1,
                text="a",
                language="en",
                deadline_s=5,
            )
    finally:
        client.close()
        server.stop(0)
    assert engine.align_requests == []


def test_engine_words_that_cover_the_text_are_stored_and_pass_the_redaction_reader():
    outcome = realign_mod.realign(_target(), ("en",), aligner=lambda **_: (GOOD, "ctc-align:m@r"))
    assert outcome.aligned and outcome.reason == ""
    assert strict_word_offsets(TEXT, outcome.words) == [(0, 4), (5, 9), (10, 13)]
    assert outcome.words[1] == {"word": "Dana", "start": 10.6, "end": 11.2, "probability": 0.0}


def test_a_language_not_listed_is_marked_not_realigned_without_calling_the_engine():
    def boom(**_: Any):
        raise AssertionError("the engine must not be called")

    outcome = realign_mod.realign(_target(language="de"), ("en",), aligner=boom)
    assert outcome.words == realign_mod.NOT_REALIGNED == []
    assert "off for language 'de'" in outcome.reason


def test_an_engine_without_span_alignment_is_marked_not_realigned():
    def missing(**_: Any):
        raise errors.EngineFeatureMissingError("no media.align", status="FAILED_PRECONDITION")

    outcome = realign_mod.realign(_target(), ("en",), aligner=missing)
    assert outcome.words == [] and "media.align" in outcome.reason


@pytest.mark.parametrize(
    "words",
    [
        _words(("Call", 10.0, 10.5), ("now", 11.3, 11.9)),
        _words(("Call", 10.0, 10.5), ("Dana", 10.6, 11.2), ("now", 11.3, 13.5)),
        _words(("Call", 9.0, 10.5), ("Dana", 10.6, 11.2), ("now", 11.3, 11.9)),
    ],
    ids=["a word is missing", "ends after the segment", "starts before the segment"],
)
def test_words_that_do_not_fit_the_text_or_the_span_are_never_stored(words):
    outcome = realign_mod.realign(_target(), ("en",), aligner=lambda **_: (words, "x"))
    assert outcome.words == [] and outcome.reason


def test_a_transient_engine_error_propagates_so_the_task_can_retry():
    def busy(**_: Any):
        raise errors.EngineBusyError("queue full", status="RESOURCE_EXHAUSTED")

    with pytest.raises(errors.EngineBusyError):
        realign_mod.realign(_target(), ("en",), aligner=busy)


@pytest.mark.parametrize(
    "error",
    [
        errors.EnginePreconditionError(
            "no model", status="FAILED_PRECONDITION", reason="MODEL_NOT_SERVED"
        ),
        errors.EngineMediaError("cannot align", status="INVALID_ARGUMENT"),
    ],
    ids=["no alignment model for the language", "the audio cannot be aligned to the text"],
)
def test_an_engine_refusal_that_a_retry_cannot_change_is_marked_not_realigned(error):
    def refuses(**_: Any):
        raise error

    outcome = realign_mod.realign(_target(), ("en",), aligner=refuses)
    assert outcome.words == [] and outcome.reason


def test_an_engine_precondition_that_is_not_a_missing_model_still_reaches_the_operator():
    def revision(**_: Any):
        raise errors.EnginePreconditionError(
            "wrong revision", status="FAILED_PRECONDITION", reason="MODEL_REVISION"
        )

    with pytest.raises(errors.EnginePreconditionError):
        realign_mod.realign(_target(), ("en",), aligner=revision)


def _run_task(monkeypatch, *, target, outcome=None, error=None, retries=0):
    written: list[Any] = []
    monkeypatch.setattr(task_mod, "session_scope", MagicMock())
    monkeypatch.setattr(task_mod.repository, "read_target", lambda db, u: target)

    def write_words(db, t, w):
        written.append(w)
        return True

    monkeypatch.setattr(task_mod.repository, "write_words", write_words)
    monkeypatch.setattr(task_mod, "get_settings_map", lambda db, keys: {keys[0]: "en"})

    def fake_realign(t, languages):
        if error:
            raise error
        return outcome

    monkeypatch.setattr(task_mod, "realign", fake_realign)
    task_mod.realign_edited_segment.push_request(retries=retries)
    try:
        result = task_mod.realign_edited_segment.run("seg-uuid")
    finally:
        task_mod.realign_edited_segment.pop_request()
    return result, written


def test_the_task_writes_the_engine_words(monkeypatch):
    words = [{"word": "Call", "start": 10.0, "end": 10.5, "probability": 0.0}]
    result, written = _run_task(monkeypatch, target=_target(), outcome=realign_mod.Outcome(words))
    assert result["status"] == "aligned" and written == [words]


def test_the_task_leaves_a_segment_that_already_has_timings_alone(monkeypatch):
    result, written = _run_task(monkeypatch, target=_target(words_cleared=False))
    assert result["status"] == "skipped" and written == []


def test_the_task_marks_not_realigned_once_the_retries_are_spent(monkeypatch):
    error = errors.EngineUnavailableError("down", status="UNAVAILABLE")
    result, written = _run_task(
        monkeypatch, target=_target(), error=error, retries=task_mod.MAX_RETRIES
    )
    assert result["status"] == "not_realigned" and written == [[]]
    assert "failed" in result["reason"]


def test_the_task_retries_a_transient_engine_error_before_that(monkeypatch):
    class RetriedError(Exception):
        pass

    seen: dict[str, Any] = {}

    def retry(**kw: Any):
        seen.update(kw)
        return RetriedError()

    monkeypatch.setattr(task_mod.realign_edited_segment, "retry", retry)
    error = errors.EngineBusyError("full", status="RESOURCE_EXHAUSTED", retry_after_s=2)
    with pytest.raises(RetriedError):
        _run_task(monkeypatch, target=_target(), error=error, retries=0)
    assert seen == {"exc": error, "countdown": 2}


def test_a_text_edit_queues_the_realignment_of_that_segment(monkeypatch):
    queued: list[str] = []
    monkeypatch.setattr(task_mod.realign_edited_segment, "delay", queued.append)
    monkeypatch.setattr(
        "app.services.search.reindex_dispatch.dispatch_transcript_reindex", lambda **_: None
    )
    monkeypatch.setattr("app.tasks.files.analytics_dispatch.dispatch_analytics", lambda *_: None)
    crud.publish_text_edit_followups(1, "file-uuid", 2, False, "seg-uuid")
    assert queued == ["seg-uuid"]

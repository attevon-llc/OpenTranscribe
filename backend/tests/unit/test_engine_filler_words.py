"""Parakeet's hesitation sounds are dropped from the mapped result unless verbatim is asked for.

Industry practice (Deepgram ``filler_words``, AssemblyAI ``disfluencies``) is a clean transcript by
default with an opt-in verbatim mode. Only a Parakeet result is filtered: Whisper does not emit them.
"""

from __future__ import annotations

import pytest

from app.engine_client._gen import engine_pb2 as pb
from app.engine_client.filler_words import FILLER_WORDS
from app.engine_client.mapping import job_result_to_raw_inference

pytestmark = pytest.mark.unit

_MODEL = "parakeet-tdt-0.6b-v3@abc"


def _result(model: str = _MODEL) -> pb.JobResult:
    result = pb.JobResult(language="en", audio_duration_s=9.0)
    result.provenance.asr_model = model
    seg = result.segments.add(text="So um, I think uh it works.", start_s=0.0, end_s=4.0)
    for i, word in enumerate(["So", "um,", "I", "think", "uh", "it", "works."]):
        seg.words.add(word=word, start_s=i * 0.5, end_s=i * 0.5 + 0.4, probability=0.9)
    only = result.segments.add(text="Uh.", start_s=5.0, end_s=5.5)
    only.words.add(word="Uh.", start_s=5.0, end_s=5.5, probability=0.9)
    return result


def _map(result: pb.JobResult, **kwargs):
    kwargs.setdefault("verbatim_fillers", False)
    return job_result_to_raw_inference(result, task_id="t", config_snapshot={}, **kwargs)


def test_parakeet_fillers_are_removed_from_words_and_text_by_default() -> None:
    raw = _map(_result())
    assert [s["text"] for s in raw.raw_segments] == ["So I think it works."]
    assert [w["word"] for w in raw.raw_segments[0]["words"]] == ["So", "I", "think", "it", "works."]


def test_a_segment_that_was_only_a_filler_is_dropped() -> None:
    assert len(_map(_result()).raw_segments) == 1


def test_verbatim_keeps_everything() -> None:
    raw = _map(_result(), verbatim_fillers=True)
    assert [s["text"] for s in raw.raw_segments] == ["So um, I think uh it works.", "Uh."]


def test_another_model_is_never_filtered() -> None:
    raw = _map(_result("whisper-large-v3-turbo@x"))
    assert raw.raw_segments[0]["text"] == "So um, I think uh it works."


def test_the_token_list_is_hesitation_sounds_only() -> None:
    assert {"uh", "um", "erm", "hmm", "uh-huh", "mhm"} <= FILLER_WORDS
    assert not FILLER_WORDS & {"oh", "ah", "er", "err", "like", "yeah", "okay", "well"}

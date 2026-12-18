"""Shared OpenAI-shaped response parser (#883): one parser for both OpenAI providers."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.services.asr._openai_response import parse_openai_segments


def _seg(text, start, end, **extra):
    return SimpleNamespace(text=text, start=start, end=end, **extra)


def _word(word, start, end):
    return SimpleNamespace(word=word, start=start, end=end)


def test_words_are_attached_to_the_segment_containing_their_midpoint():
    resp = SimpleNamespace(
        text="hi there you",
        segments=[_seg("hi there", 0.0, 1.0), _seg("you", 1.0, 2.0)],
        words=[_word("hi", 0.0, 0.4), _word("there", 0.5, 0.9), _word("you", 1.2, 1.8)],
    )
    first, second = parse_openai_segments(resp)
    assert [w.word for w in first.words] == ["hi", "there"]
    assert [w.word for w in second.words] == ["you"]
    assert first.words[1].start == pytest.approx(0.5)


def test_word_outside_every_segment_goes_to_the_nearest():
    resp = SimpleNamespace(
        text="a b",
        segments=[_seg("a", 0.0, 1.0), _seg("b", 5.0, 6.0)],
        words=[_word("x", 4.0, 4.2)],
    )
    first, second = parse_openai_segments(resp)
    assert first.words == []
    assert [w.word for w in second.words] == ["x"]


def test_words_without_segments_make_one_timed_segment():
    resp = SimpleNamespace(text="hi there", words=[_word("hi", 0.2, 0.5), _word("there", 0.6, 1.0)])
    (segment,) = parse_openai_segments(resp)
    assert (segment.start, segment.end) == (0.2, 1.0)
    assert len(segment.words) == 2


def test_text_only_response_is_one_untimed_segment():
    (segment,) = parse_openai_segments(SimpleNamespace(text="plain"))
    assert (segment.text, segment.start, segment.end, segment.words) == ("plain", 0.0, 0.0, [])


def test_speaker_and_logprob_mapping():
    resp = SimpleNamespace(
        text="x",
        segments=[_seg("x", 0.0, 1.0, speaker="Speaker 1", avg_logprob=0.0), _seg("y", 1.0, 2.0)],
    )
    spoken, silent = parse_openai_segments(resp)
    assert spoken.speaker is not None and spoken.speaker.startswith("SPEAKER_")
    assert spoken.confidence == 1.0
    assert silent.speaker is None and silent.confidence is None

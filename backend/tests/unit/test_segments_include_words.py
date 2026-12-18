"""``segments?include=words``: word timings with character offsets into the text as returned.

Pure tests over ``app.services.transcripts.segment_words``; no database.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any

import pytest

from app.schemas.transcript import TranscriptSegment
from app.services.redaction.spans import apply_redactions
from app.services.transcripts.segment_words import wire_words
from app.services.transcripts.segment_words import with_words

pytestmark = pytest.mark.unit


def _words(*tokens: str) -> list[dict[str, Any]]:
    return [{"word": t, "start": i * 0.5, "end": i * 0.5 + 0.4} for i, t in enumerate(tokens)]


def test_offsets_index_the_returned_text():
    text = "Hello there, world."
    out = wire_words(text, _words("Hello", "there,", "world."), text, [], "label")
    assert out == [
        (0.0, 0.4, 0, 5, None),
        (0.5, 0.9, 6, 12, None),
        (1.0, 1.4, 13, 19, None),
    ]
    assert out is not None
    assert [text[c:d] for _, _, c, d, _score in out] == ["Hello", "there,", "world."]


def test_offsets_are_taken_after_redaction_and_masked_words_are_dropped():
    text = "call John Smith now"
    spans = [{"char_start": 5, "char_end": 15, "category": "pii", "entity_type": "NAME"}]
    masked, applied = apply_redactions(text, spans, style="label")
    assert masked == "call [NAME] now"
    out = wire_words(
        text,
        _words("call", "John", "Smith", "now"),
        masked,
        [a.model_dump() for a in applied],
        "label",
    )
    assert out is not None
    assert [masked[c:d] for _, _, c, d, _score in out] == ["call", "now"]
    assert out[1][:2] == (1.5, 1.9)


@pytest.mark.parametrize("style", ["label", "asterisks", "first_letter", "blur"])
def test_every_mask_style_keeps_offsets_aligned(style):
    text = "mail bob@x.io please"
    spans = [{"char_start": 5, "char_end": 13, "category": "pii", "entity_type": "EMAIL"}]
    masked, applied = apply_redactions(text, spans, style=style)
    out = wire_words(
        text, _words("mail", "bob@x.io", "please"), masked, [a.model_dump() for a in applied], style
    )
    assert out is not None
    assert [masked[c:d] for _, _, c, d, _score in out] == ["mail", "please"]


def test_edited_text_gives_null():
    assert (
        wire_words(
            "Hello brave world", _words("Hello", "there", "world"), "Hello brave world", [], "label"
        )
        is None
    )


def test_words_out_of_order_give_null():
    assert wire_words("b a", _words("a", "b"), "b a", [], "label") is None


def test_no_stored_words_give_null():
    assert wire_words("hi", None, "hi", [], "label") is None
    assert wire_words("hi", [], "hi", [], "label") is None


def test_untimed_words_are_skipped_not_fatal():
    words: list[dict[str, Any]] = [
        {"word": "a", "start": 0.0, "end": 0.2},
        {"word": "b"},
        {"word": "c", "start": 1.0, "end": 1.2},
    ]
    assert wire_words("a b c", words, "a b c", [], "label") == [
        (0.0, 0.2, 0, 1, None),
        (1.0, 1.2, 4, 5, None),
    ]


def test_each_word_carries_its_recognition_score():
    words: list[dict[str, Any]] = [
        {"word": "so", "start": 0.0, "end": 0.2, "score": 0.93},
        {"word": "um", "start": 0.2, "end": 0.4, "score": 0.31},
        {"word": "yes", "start": 0.4, "end": 0.6},
    ]
    out = wire_words("so um yes", words, "so um yes", [], "label")
    assert out is not None
    assert [score for *_, score in out] == [0.93, 0.31, None]


def _segment(text: str) -> TranscriptSegment:
    return TranscriptSegment.model_validate(
        {
            "uuid": uuid.uuid4(),
            "media_file_id": uuid.uuid4(),
            "text": text,
            "start_time": 0.0,
            "end_time": 2.0,
            "created_at": "2026-12-06T00:00:00",
        }
    )


@pytest.mark.parametrize(
    ("stored", "expected"),
    [([], True), (None, False), (_words("a", "b"), False)],
    ids=["engine could not re-align", "no timings stored", "timed"],
)
def test_only_the_empty_marker_reads_as_not_realigned(stored, expected):
    """``[]`` is what ``realign_edited_segment`` stores when it gave up; ASR stores null instead."""
    row = SimpleNamespace(text="a b", words=stored)
    [out] = with_words([row], [_segment("a b")], None)
    assert out.words_not_realigned is expected

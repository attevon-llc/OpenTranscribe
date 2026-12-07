"""A text edit leaves word timings that no longer describe the text (E-2 part 1).

Media redaction mutes audio over the words a span maps to. After an edit that adds or moves a
name, the old ``words`` put the mute on the wrong interval or on none, which is a privacy
failure. The edit therefore clears the segment's words, and the strict offset reader refuses a
words list that does not cover the text, so a segment edited before this fix cannot be muted
from timings that are not its own either.

Part 2, re-aligning the edited segment's words through the engine's ``Align`` call, is separate.
"""

from __future__ import annotations

import pytest

from app.core.redaction_config import EffectiveRedactionConfig
from app.services.redaction.spans import StaleWordTimingsError
from app.services.redaction.spans import strict_word_offsets
from tests.redaction.segment_put_harness import put_segment_text

WORDS = [
    {"word": "Hello", "start": 0.0, "end": 0.4},
    {"word": "Dave,", "start": 0.4, "end": 0.9},
    {"word": "thanks", "start": 0.9, "end": 1.3},
]


def _edit(monkeypatch: pytest.MonkeyPatch, new_text: str, seen: list | None = None):
    return put_segment_text(
        monkeypatch,
        new_text,
        EffectiveRedactionConfig(enabled=False),
        stored_text="Hello Dave, thanks",
        words=[dict(w) for w in WORDS],
        redetect_seen=seen,
    )


def test_a_text_edit_clears_the_words_it_made_stale(monkeypatch):
    assert _edit(monkeypatch, "Hello Dave Smith, thanks").words is None


def test_the_edit_is_re_detected_against_cleared_words_not_stale_ones(monkeypatch):
    seen: list = []

    _edit(monkeypatch, "Hello Dave Smith, thanks", seen)

    assert seen == [None], "spans mapped onto the old words would point at the wrong audio"


def test_an_edit_that_changes_no_text_keeps_the_words(monkeypatch):
    assert _edit(monkeypatch, "Hello Dave, thanks").words == WORDS


def test_strict_offsets_follow_words_that_cover_the_text():
    offsets = strict_word_offsets("Hello Dave, thanks", WORDS)

    assert offsets == [(0, 5), (6, 11), (12, 18)]


def test_strict_offsets_refuse_a_text_with_no_timings():
    with pytest.raises(StaleWordTimingsError):
        strict_word_offsets("Hello Dave, thanks", None)


def test_strict_offsets_refuse_words_the_text_has_moved_past():
    """A name inserted by an edit has no word, so the words no longer cover the text."""
    with pytest.raises(StaleWordTimingsError):
        strict_word_offsets("Hello Dave Smith, thanks", WORDS)


def test_strict_offsets_refuse_a_word_the_text_no_longer_contains():
    with pytest.raises(StaleWordTimingsError):
        strict_word_offsets("Hello Dan, thanks", WORDS)


def test_strict_offsets_do_not_fall_back_to_an_earlier_match():
    """``build_word_offsets`` re-searches from the start, which maps a span onto the wrong word."""
    words = [{"word": "Dave"}, {"word": "met"}, {"word": "Dave"}]

    assert strict_word_offsets("Dave met Dave", words) == [(0, 4), (5, 8), (9, 13)]
    with pytest.raises(StaleWordTimingsError):
        strict_word_offsets("met Dave", words)


def test_an_empty_text_needs_no_timings():
    assert strict_word_offsets("", None) == []

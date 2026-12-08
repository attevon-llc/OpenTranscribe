"""``strict_word_offsets`` and ``shift_offsets_through_masks``, pinned branch by branch.

Media redaction mutes audio over the words a span maps to, and the segment words endpoint hands
a client character ranges into the *masked* text. Both go wrong silently: an interval muted on
the wrong word, a highlight on the wrong characters, with every other test green. These
functions are pure, so each branch gets a case that fails if the branch changes.
"""

from __future__ import annotations

import logging

import pytest

from app.services.redaction.spans import MalformedSpanError
from app.services.redaction.spans import RedactionSpan
from app.services.redaction.spans import StaleWordTimingsError
from app.services.redaction.spans import shift_offsets_through_masks
from app.services.redaction.spans import strict_word_offsets


def _words(*tokens: str) -> list[dict]:
    return [{"word": t} for t in tokens]


class TestStrictWordOffsets:
    @pytest.mark.parametrize("words", [None, [], _words("x")])
    def test_text_with_no_words_in_it_needs_no_timings(self, words):
        assert strict_word_offsets("   \n ", words) == []

    @pytest.mark.parametrize("words", [None, []])
    def test_text_with_no_timings_is_stale(self, words):
        with pytest.raises(StaleWordTimingsError) as raised:
            strict_word_offsets("Hello", words)
        assert str(raised.value) == "the segment has no word timings"

    def test_offsets_are_each_words_own_range_in_order(self):
        assert strict_word_offsets("aa aa  bb", _words("aa", "aa", "bb")) == [
            (0, 2),
            (3, 5),
            (7, 9),
        ]

    def test_a_word_directly_after_the_previous_one_is_found_at_the_cursor(self):
        assert strict_word_offsets("aa", _words("a", "a")) == [(0, 1), (1, 2)]

    def test_a_token_is_stripped_before_it_is_searched(self):
        assert strict_word_offsets("Hi there", _words(" Hi ", "there\n")) == [(0, 2), (3, 8)]

    def test_a_non_string_token_is_read_as_its_text(self):
        assert strict_word_offsets("go 5 now", [{"word": "go"}, {"word": 5}, {"word": "now"}]) == [
            (0, 2),
            (3, 4),
            (5, 8),
        ]

    @pytest.mark.parametrize("blank", [{"word": ""}, {"word": "  "}, {}])
    def test_a_timing_with_no_word_is_a_zero_width_offset_at_the_cursor(self, blank):
        assert strict_word_offsets("Hi there", [{"word": "Hi"}, blank, {"word": "there"}]) == [
            (0, 2),
            (2, 2),
            (3, 8),
        ]

    def test_a_leading_blank_timing_sits_at_zero_and_does_not_move_the_cursor(self):
        assert strict_word_offsets("Hi", [{}, {"word": "Hi"}]) == [(0, 0), (0, 2)]

    def test_a_token_missing_from_the_rest_of_the_text_names_the_word_and_the_cursor(self):
        with pytest.raises(StaleWordTimingsError) as raised:
            strict_word_offsets("Hi Bob", _words("Hi", "Dave"))
        assert str(raised.value) == "word 'Dave' is not in the text after offset 2"

    def test_a_token_found_only_before_the_cursor_is_not_found(self):
        with pytest.raises(StaleWordTimingsError) as raised:
            strict_word_offsets("!there", _words("there", "there"))
        assert str(raised.value) == "word 'there' is not in the text after offset 6"

    @pytest.mark.parametrize("gap", ["X", " X ", "5", "é", ", X "])
    def test_a_word_between_two_timed_words_is_stale(self, gap):
        text = f"Hi{gap}there"
        with pytest.raises(StaleWordTimingsError) as raised:
            strict_word_offsets(text, _words("Hi", "there"))
        assert str(raised.value) == "text before 'there' has words no timing covers"

    @pytest.mark.parametrize("gap", [" ", ", ", " - ", "…", "\n"])
    def test_punctuation_and_space_between_timed_words_are_fine(self, gap):
        text = f"Hi{gap}there"
        assert strict_word_offsets(text, _words("Hi", "there")) == [
            (0, 2),
            (2 + len(gap), 7 + len(gap)),
        ]

    @pytest.mark.parametrize("tail", ["x", " more", "7", "é"])
    def test_a_word_after_the_last_timed_word_is_stale(self, tail):
        with pytest.raises(StaleWordTimingsError) as raised:
            strict_word_offsets(f"Hi there{tail}", _words("Hi", "there"))
        assert str(raised.value) == "text after the last timed word has words no timing covers"

    @pytest.mark.parametrize("tail", ["", "!", " ...", "\n"])
    def test_trailing_punctuation_is_fine(self, tail):
        assert strict_word_offsets(f"Hi there{tail}", _words("Hi", "there")) == [(0, 2), (3, 8)]

    def test_the_text_after_a_trailing_blank_timing_is_still_checked(self):
        with pytest.raises(StaleWordTimingsError) as raised:
            strict_word_offsets("Hi extra", [{"word": "Hi"}, {}])
        assert str(raised.value) == "text after the last timed word has words no timing covers"


def _span(start: int, end: int, entity: str = "NAME", **kw) -> RedactionSpan:
    return RedactionSpan(char_start=start, char_end=end, category="pii", entity_type=entity, **kw)


TEXT = "My name is Dave Smith ok"  # "Dave Smith" is [11, 21)


class TestShiftOffsetsThroughMasks:
    def test_no_masks_leaves_every_offset_where_it_was(self):
        assert shift_offsets_through_masks(TEXT, [], "label", [(0, 2), (22, 24)]) == [
            (0, 2),
            (22, 24),
        ]

    def test_offsets_before_a_mask_stay_and_after_it_move_by_the_length_change(self):
        # "[NAME]" is 6 chars for 10 chars of text: everything after moves left by 4.
        moved = shift_offsets_through_masks(TEXT, [_span(11, 21)], "label", [(0, 2), (22, 24)])
        assert moved == [(0, 2), (18, 20)]
        masked = "My name is [NAME] ok"
        assert masked[18:20] == TEXT[22:24] == "ok"

    def test_an_offset_overlapping_a_mask_has_no_place_in_the_masked_text(self):
        got = shift_offsets_through_masks(
            TEXT, [_span(11, 21)], "label", [(11, 15), (16, 21), (9, 13), (19, 23), (10, 22)]
        )
        assert got == [None] * 5

    def test_an_offset_that_only_touches_a_mask_edge_is_not_overlapping_it(self):
        got = shift_offsets_through_masks(TEXT, [_span(11, 21)], "label", [(7, 11), (21, 24)])
        assert got == [(7, 11), (17, 20)]

    def test_each_mask_before_an_offset_adds_its_own_length_change(self):
        text = "aaa bbb ccc ddd"
        spans = [_span(0, 3, "AB"), _span(4, 7, "LONGER")]  # [AB] is +1, [LONGER] is +5
        assert shift_offsets_through_masks(text, spans, "label", [(8, 11), (12, 15)]) == [
            (14, 17),
            (18, 21),
        ]

    def test_masks_are_applied_in_text_order_whatever_order_they_arrive_in(self):
        text = "aaa bbb ccc"
        in_order = [_span(0, 3, "AB"), _span(4, 7, "LONGER")]
        assert shift_offsets_through_masks(text, in_order[::-1], "label", [(8, 11)]) == (
            shift_offsets_through_masks(text, in_order, "label", [(8, 11)])
        )
        assert shift_offsets_through_masks(text, in_order[::-1], "label", [(4, 7), (8, 11)]) == [
            None,
            (8 + 1 + 5, 11 + 1 + 5),
        ]

    def test_an_offset_between_two_masks_only_moves_by_the_first(self):
        text = "aaa bbb ccc"
        spans = [_span(0, 3, "AB"), _span(8, 11, "LONGER")]
        assert shift_offsets_through_masks(text, spans, "label", [(4, 7)]) == [(5, 8)]

    def test_the_style_decides_how_far_a_mask_moves_what_follows(self):
        text = "x Dave y"  # "Dave" is [2, 6)
        mask = [_span(2, 6)]
        offsets = [(7, 8)]
        assert shift_offsets_through_masks(text, mask, "label", offsets) == [(9, 10)]  # [NAME]
        assert shift_offsets_through_masks(text, mask, "asterisks", offsets) == [(7, 8)]
        assert shift_offsets_through_masks(text, mask, "first_letter", offsets) == [(7, 8)]
        blurred = '<span class="redacted" data-cat="pii">Dave</span>'
        grown = len(blurred) - len("Dave")
        assert shift_offsets_through_masks(text, mask, "blur", offsets) == [(7 + grown, 8 + grown)]

    def test_an_unknown_style_moves_offsets_as_the_label_style_does(self):
        text = "x Dave y"
        assert shift_offsets_through_masks(text, [_span(2, 6)], "bogus", [(7, 8)]) == [(9, 10)]

    def test_masks_may_arrive_as_dicts_as_they_do_from_the_cached_column(self):
        raw = _span(11, 21).model_dump()
        assert shift_offsets_through_masks(TEXT, [raw], "label", [(22, 24)]) == [(18, 20)]

    def test_an_entry_that_is_not_a_span_masks_nothing(self):
        got = shift_offsets_through_masks(
            TEXT, [{"score": 0.9}, "noise", None, _span(11, 21)], "label", [(0, 2), (22, 24)]
        )
        assert got == [(0, 2), (18, 20)]

    def test_a_cached_span_that_cannot_be_read_fails_closed(self, caplog):
        with caplog.at_level(logging.ERROR), pytest.raises(MalformedSpanError):
            shift_offsets_through_masks(TEXT, [{"char_start": 11}], "label", [(22, 24)])

    def test_no_offsets_gives_no_result(self):
        assert shift_offsets_through_masks(TEXT, [_span(11, 21)], "label", []) == []

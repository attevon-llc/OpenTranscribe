"""The audio-mask intervals: which stretches of a recording are silenced, and what is widened.

The audio is what a reader hears; every interval here is a stretch they must not. So the
failures these tests pin are all one direction: an interval too NARROW (a word left audible),
never too wide. ``intervals_for`` is pure, so the segments are plain namespaces.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.core import redaction_defaults
from app.core.redaction_config import EffectiveRedactionConfig
from app.services.redaction.audio_mask import AudioMaskError
from app.services.redaction.audio_mask import audio_mask_fingerprint
from app.services.redaction.audio_mask import intervals_for as _intervals_for

PAD = redaction_defaults.AUDIO_MASK_PAD_S
GAP = redaction_defaults.AUDIO_MASK_MERGE_GAP_S


def _intervals(segments, cfg, *, revealed) -> list[tuple[float, float]]:
    """``intervals_for`` rounded to the millisecond, so the floats compare exactly."""
    return [(round(s, 3), round(e, 3)) for s, e in _intervals_for(segments, cfg, revealed=revealed)]


def _want(start: float, end: float) -> tuple[float, float]:
    return (round(start, 3), round(end, 3))


def _words(*timed: tuple[str, float, float]) -> list[dict]:
    return [{"word": w, "start": s, "end": e} for w, s, e in timed]


def _span(text: str, token: str, category: str = "profanity", **extra) -> dict:
    start = text.index(token)
    return {
        "char_start": start,
        "char_end": start + len(token),
        "category": category,
        "entity_type": category.upper(),
        "detector": "wordlist",
        "confidence": 1.0,
        **extra,
    }


def _segment(
    text: str,
    words: list[dict] | None,
    spans: list[dict] | None,
    start: float = 0.0,
    end: float = 10.0,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=1, start_time=start, end_time=end, text=text, words=words, redactions=spans
    )


def _cfg(*categories: str, locked: tuple[str, ...] = ()) -> EffectiveRedactionConfig:
    return EffectiveRedactionConfig(
        enabled=True,
        enabled_categories=set(categories),
        locked_categories=set(locked),
    )


TEXT = "call me maybe tonight"
WORDS = _words(("call", 1.0, 1.3), ("me", 1.3, 1.5), ("maybe", 5.0, 5.4), ("tonight", 5.4, 6.0))


def test_a_masked_word_is_silenced_with_a_pad_on_each_side() -> None:
    segment = _segment(TEXT, WORDS, [_span(TEXT, "maybe")])
    assert _intervals([segment], _cfg("profanity"), revealed=set()) == [_want(5.0 - PAD, 5.4 + PAD)]


def test_the_pad_never_reaches_before_the_start_of_the_recording() -> None:
    early = _words(
        ("call", 0.05, 0.3), ("me", 0.3, 0.5), ("maybe", 5.0, 5.4), ("tonight", 5.4, 6.0)
    )
    segment = _segment(TEXT, early, [_span(TEXT, "call")], start=0.0)
    [(start, end)] = _intervals([segment], _cfg("profanity"), revealed=set())
    assert (start, end) == (0.0, round(0.3 + PAD, 3))


def test_intervals_closer_than_the_merge_gap_become_one() -> None:
    # After padding the gap is 0.2 s (< 0.3 s): one interval, not two with an audible 0.2 s between.
    words = _words(("aa", 1.0, 1.2), ("bb", 1.7, 1.9))
    segment = _segment("aa bb", words, [_span("aa bb", "aa"), _span("aa bb", "bb")])
    assert _intervals([segment], _cfg("profanity"), revealed=set()) == [_want(1.0 - PAD, 1.9 + PAD)]


def test_intervals_a_merge_gap_or_more_apart_stay_apart() -> None:
    far = 1.2 + 2 * PAD + GAP + 0.01
    words = _words(("aa", 1.0, 1.2), ("bb", far, far + 0.2))
    segment = _segment("aa bb", words, [_span("aa bb", "aa"), _span("aa bb", "bb")])
    assert len(_intervals([segment], _cfg("profanity"), revealed=set())) == 2


def test_a_toxicity_span_silences_the_whole_segment() -> None:
    segment = _segment(TEXT, WORDS, [_span(TEXT, "me", "toxicity")], start=0.5, end=6.5)
    assert _intervals([segment], _cfg("toxicity"), revealed=set()) == [_want(0.5 - PAD, 6.5 + PAD)]


def test_a_category_the_reader_does_not_mask_is_left_audible() -> None:
    segment = _segment(TEXT, WORDS, [_span(TEXT, "maybe", "pii")])
    assert _intervals([segment], _cfg("profanity"), revealed=set()) == []


def test_a_revealed_category_is_left_audible() -> None:
    segment = _segment(TEXT, WORDS, [_span(TEXT, "maybe")])
    assert _intervals([segment], _cfg("profanity"), revealed={"profanity"}) == []


def test_a_locked_category_is_silenced_even_when_it_is_asked_to_be_revealed() -> None:
    segment = _segment(TEXT, WORDS, [_span(TEXT, "maybe")])
    cfg = _cfg("profanity", locked=("profanity",))
    assert _intervals([segment], cfg, revealed={"profanity"}) == [_want(5.0 - PAD, 5.4 + PAD)]


def test_a_policy_that_masks_nothing_has_no_intervals() -> None:
    segment = _segment(TEXT, WORDS, [_span(TEXT, "maybe")])
    off = EffectiveRedactionConfig(enabled=False, enabled_categories={"profanity"})
    assert _intervals([segment], off, revealed=set()) == []
    assert _intervals([segment], _cfg(), revealed=set()) == []


def test_a_segment_without_spans_contributes_nothing() -> None:
    assert _intervals([_segment(TEXT, WORDS, None)], _cfg("profanity"), revealed=set()) == []
    assert _intervals([_segment(TEXT, WORDS, [])], _cfg("profanity"), revealed=set()) == []


def test_stale_word_timings_widen_to_the_whole_segment() -> None:
    # The text was edited after the timings were taken: the words say "maybe", the text no
    # longer does, so no word range can be trusted.
    edited = "call me definitely tonight"
    segment = _segment(edited, WORDS, [_span(edited, "definitely")], start=0.5, end=6.5)
    assert _intervals([segment], _cfg("profanity"), revealed=set()) == [_want(0.5 - PAD, 6.5 + PAD)]


def test_missing_word_timings_widen_to_the_whole_segment() -> None:
    segment = _segment(TEXT, None, [_span(TEXT, "maybe")], start=0.5, end=6.5)
    assert _intervals([segment], _cfg("profanity"), revealed=set()) == [_want(0.5 - PAD, 6.5 + PAD)]


def test_a_masked_word_with_no_timing_widens_to_the_whole_segment() -> None:
    words = _words(("call", 1.0, 1.3), ("me", 1.3, 1.5), ("maybe", 5.0, 5.4), ("tonight", 5.4, 6.0))
    words[2] = {"word": "maybe", "start": None, "end": None}
    segment = _segment(TEXT, words, [_span(TEXT, "maybe")], start=0.5, end=6.5)
    assert _intervals([segment], _cfg("profanity"), revealed=set()) == [_want(0.5 - PAD, 6.5 + PAD)]


def test_a_span_that_cannot_be_read_refuses_instead_of_skipping_it() -> None:
    broken = {"char_start": "x", "char_end": 3, "category": "profanity", "entity_type": "X"}
    segment = _segment(TEXT, WORDS, [broken])
    with pytest.raises(AudioMaskError):
        _intervals([segment], _cfg("profanity"), revealed=set())


def test_segments_are_merged_across_the_recording_and_returned_in_order() -> None:
    later = _segment(TEXT, WORDS, [_span(TEXT, "maybe")], start=0.0, end=10.0)
    other_words = _words(("aa", 20.0, 20.5))
    earlier = _segment("aa", other_words, [_span("aa", "aa")], start=20.0, end=21.0)
    out = _intervals([earlier, later], _cfg("profanity"), revealed=set())
    assert out == [_want(5.0 - PAD, 5.4 + PAD), _want(20.0 - PAD, 20.5 + PAD)]


def test_the_fingerprint_follows_the_intervals_the_style_and_nothing_else() -> None:
    a = [(1.0, 2.0), (5.0, 6.0)]
    assert audio_mask_fingerprint(a, "mute") == audio_mask_fingerprint(list(a), "mute")
    assert audio_mask_fingerprint(a, "mute") != audio_mask_fingerprint(a, "tone")
    assert audio_mask_fingerprint(a, "mute") != audio_mask_fingerprint([(1.0, 2.0)], "mute")
    # A change under a millisecond is not a different render.
    assert audio_mask_fingerprint([(1.0, 2.0004)], "mute") == audio_mask_fingerprint(
        [(1.0, 2.0)], "mute"
    )
    assert len(audio_mask_fingerprint(a, "mute")) == 12


def test_the_pad_and_the_merge_gap_are_the_designed_constants() -> None:
    # Security R6 (docs/design/v080_optimization_plan.md section 7): 150 ms each side, merged
    # when under 300 ms. A smaller pad leaves word onsets audible, so changing either is a
    # decision, not a tweak.
    assert (PAD, GAP) == (0.15, 0.3)

"""Tests for ``app/services/diarization/segment_dedup.py``.

This module is WhisperX's segment cleanup pass: it merges the coarse VAD-chunked
segments a batched transcription run also emits alongside their fine-grained
sentence subsegments, splits multi-sentence segments with NLTK, and clamps
adjacent-segment overlaps. It runs on every completed transcription
(``clean_segments`` is called from the storage pipeline).

Six defects were found and verified against the real function (not inferred
from reading the source) before being fixed. All six are now fixed in production
code and asserted here as fixes (1-6 below):

1. **FIXED — the docstring lied about the default.** ``deduplicate_segments``'s
   docstring said ``overlap_threshold`` defaults to ``0.8``; the signature
   actually defaults to ``0.6`` (and still does — the default itself was never
   changed, only the documentation). The docstring now says ``0.6``.

2. **FIXED — Phase 1's containment mask was order-dependent.** It used to
   mutate ``keep`` while iterating and re-read it in the same pass
   (``contained_mask`` ANDed against the *current*, partially-mutated ``keep``
   array), so a segment already marked for removal earlier in the loop was
   silently excluded from counting toward a *later* segment's coverage, even
   though it still geometrically overlapped that later segment — making the
   result depend on iteration/processing order. The fix computes
   ``contained_mask`` against ``original_keep``, a fixed snapshot taken before
   Phase 1 starts (all-True, since Phase 1 is the first phase to remove
   anything), while still writing removals into the live ``keep`` array.
   Pinned below with a test that runs the same containment scenario via two
   different input orderings and asserts an identical result.

3. **FIXED — Phase 2 (exact-duplicate) and Phase 3 (similar-text) dedup only
   ever compared ADJACENT pairs in ``kept_indices``.** A duplicate two or more
   positions apart in the kept list was invisible to both phases. Both phases
   now compare each candidate against every other still-kept segment (a full
   pairwise scan over the already-reduced kept set — segment counts here are
   in the hundreds per file at most, bounded by
   ``DEFAULT_RECORDING_MAX_DURATION``, so this is cheap and simpler than a
   windowed heuristic). Pinned below with a non-adjacent exact duplicate
   (Phase 2) and a non-adjacent time-overlapping near-duplicate (Phase 3),
   each now correctly removed/merged.

4. **FIXED — ``_map_words_to_sentence`` gave up at the first non-matching word and
   never resumed**, so every word after one normalization mismatch between a
   transcription word and NLTK's sentence text was silently lost from the output
   (and the next sentence lost its word timing too). Words are now assigned to
   sentences by ``_assign_words_to_sentences``: a word that no sentence can claim
   stays with the sentence of the word before it, so every input word lands in
   exactly one output sentence, in order.

5. **FIXED — ``_clamp_overlapping_timestamps`` could invert a segment.** It moved
   ``start`` to the previous segment's ``end`` without looking at ``end``, so a kept
   child wholly inside the previous segment came back with ``start > end`` (60.0 / 52.5
   in the ``dedup_contained`` golden). A segment is now moved only when it extends past
   the previous end; one wholly inside keeps its true times, and nothing is dropped.

6. **FIXED — the word-timed split path dropped the parent's ``speaker`` while the
   no-words path kept it.** Both now carry it.

Each fix has a regression test below that failed on the old code.
"""

from __future__ import annotations

import itertools
from typing import Any

import pytest

from app.services.diarization.segment_dedup import _EXACT_DUPLICATE_MAX_GAP_S
from app.services.diarization.segment_dedup import _assign_words_to_sentences
from app.services.diarization.segment_dedup import _clamp_overlapping_timestamps
from app.services.diarization.segment_dedup import clean_segments
from app.services.diarization.segment_dedup import deduplicate_segments
from app.services.diarization.segment_dedup import split_sentences

pytestmark = pytest.mark.usefixtures("fake_text_engine")


def _segment(start: float, end: float, text: str, **extra: Any) -> dict[str, Any]:
    seg: dict[str, Any] = {"start": start, "end": end, "text": text}
    seg.update(extra)
    return seg


# ---------------------------------------------------------------------------
# 1. FIXED: docstring now matches the actual overlap_threshold default (0.6)
# ---------------------------------------------------------------------------


def _threshold_fixture() -> list[dict[str, Any]]:
    """Two segments whose coverage lands at exactly 0.7 — between the two candidates.

    A [0, 10] outer segment fully covers the first 7 of its 10 seconds with a
    single inner segment [0, 7]. ``_compute_coverage`` therefore reports
    7 / 10 == 0.7 for the outer segment. 0.7 clears a 0.6 threshold and misses
    a 0.8 one, so this fixture distinguishes the two candidate defaults by
    whether the outer segment gets removed.
    """
    outer = _segment(0.0, 10.0, "A coarse segment that spans the whole range.")
    inner = _segment(0.0, 7.0, "A different, fine-grained segment.")
    return [outer, inner]


def test_explicit_0_8_threshold_keeps_the_070_coverage_segment():
    """A higher, non-default threshold (0.8) does not remove a 0.7-covered segment."""
    result = deduplicate_segments(_threshold_fixture(), overlap_threshold=0.8)

    assert len(result) == 2
    assert result[0]["end"] == 10.0
    assert result[1]["end"] == 7.0


def test_explicit_0_6_threshold_removes_the_070_coverage_segment():
    """The actual signature default (0.6), passed explicitly, removes a 0.7-covered segment."""
    result = deduplicate_segments(_threshold_fixture(), overlap_threshold=0.6)

    assert len(result) == 1
    assert result[0]["end"] == 7.0


def test_calling_with_no_threshold_argument_uses_0_6():
    """Calling with no ``overlap_threshold`` argument reproduces the 0.6 control exactly.

    This is the behavior the docstring must describe: the default removes the
    0.7-covered outer segment, matching ``overlap_threshold=0.6`` explicitly,
    not ``overlap_threshold=0.8``.
    """
    result = deduplicate_segments(_threshold_fixture())

    assert len(result) == 1
    assert result[0]["end"] == 7.0
    assert result[0]["text"] == "A different, fine-grained segment."


def test_docstring_documents_the_real_0_6_default():
    """The docstring text itself must state the real default, not the old 0.8 claim."""
    docstring = deduplicate_segments.__doc__
    assert docstring is not None
    assert "default 0.6" in docstring
    assert "default 0.8" not in docstring


# ---------------------------------------------------------------------------
# 2. FIXED: Phase 1's containment mask no longer depends on processing order
# ---------------------------------------------------------------------------


def _order_dependence_fixture() -> tuple[dict, dict, dict, dict]:
    """Four same/near-start segments that used to expose Phase 1's mutation bug.

    P [0, 15], Q [0, 10], R [0, 8] all start at 0.0 (``np.lexsort`` tie-breaks
    that group by duration, longest first, so P is processed before Q before
    R regardless of input list order). S [0.02, 16.0] starts just after and
    is always processed last.

    * P [0, 15] is evaluated first. Q [0, 10] and R [0, 8] are both
      candidates, and their union covers [0, 10] of P's 15s span:
      coverage = 10/15 = 0.667 >= 0.6, so P is removed.
    * Q [0, 10] is evaluated next. Only R [0, 8] is a candidate;
      coverage = 8/10 = 0.8 >= 0.6, so Q is removed too.
    * R [0, 8] has no smaller candidates and survives.
    * S [0.02, 16.0] is evaluated last. P and Q were already marked removed
      earlier in the loop, but the fix computes ``contained_mask`` against a
      fixed snapshot of the ORIGINAL segment set, so P and Q still count
      toward S's coverage even though they're gone from the live ``keep``
      array. The union of P/Q/R clipped to S's range is dominated by P alone:
      [0.02, 15], giving coverage (15 - 0.02) / (16.0 - 0.02) ~= 0.9374 >= 0.6
      — so S is ALSO removed. (Before the fix, S's ``contained_mask`` only
      saw R, giving coverage (8 - 0.02) / 15.98 ~= 0.4994 < 0.6, and S
      survived — a result that depended on P and Q having already been
      processed and marked removed.)

    Only R survives: it is the one segment nothing else fully contains.
    """
    p = _segment(0.0, 15.0, "ppp text alpha one two three four five.")
    q = _segment(0.0, 10.0, "qqq text bravo six seven eight nine ten.")
    r = _segment(0.0, 8.0, "rrr text charlie eleven twelve thirteen.")
    s = _segment(0.02, 16.0, "sss text delta fourteen fifteen sixteen seventeen.")
    return p, q, r, s


def test_phase1_containment_counts_already_removed_candidates():
    """The fix: candidates removed earlier in the loop still count toward later coverage.

    S used to survive because P and Q had already been marked removed by the
    time S was evaluated. With the fix, S is correctly removed too, because
    coverage is computed against the fixed original snapshot, not the live,
    mutating ``keep`` array. Only R — the segment nothing else fully
    contains — survives.
    """
    p, q, r, s = _order_dependence_fixture()

    result = deduplicate_segments([p, q, r, s])

    assert len(result) == 1
    assert (result[0]["start"], result[0]["end"]) == (0.0, 8.0)
    assert result[0]["text"] == "rrr text charlie eleven twelve thirteen."


def test_phase1_containment_result_independent_of_input_list_order():
    """The result must not depend on the order segments are handed in.

    Runs the same containment scenario through ``deduplicate_segments`` with
    the four segments in two different input orders (as originally
    constructed, and reversed) and asserts the outputs are identical. Proves
    the fix's coverage computation is a pure function of the segment set,
    not of processing/iteration order.
    """
    p, q, r, s = _order_dependence_fixture()

    forward_order = deduplicate_segments([p, q, r, s])
    reverse_order = deduplicate_segments([s, r, q, p])
    shuffled_order = deduplicate_segments([r, s, p, q])

    assert forward_order == reverse_order == shuffled_order
    assert len(forward_order) == 1
    assert forward_order[0]["text"] == "rrr text charlie eleven twelve thirteen."


# ---------------------------------------------------------------------------
# 3a. FIXED: Phase 2 (exact-duplicate) now compares beyond adjacent pairs
# ---------------------------------------------------------------------------


def test_phase2_catches_an_exact_duplicate_two_positions_apart():
    """The fix: an exact text duplicate is caught even with a segment between them.

    Segments at positions 0 and 2 have byte-identical text; position 1 is
    unrelated and does not time-overlap either, so Phase 1 leaves all three
    kept. Phase 2 now compares each kept segment against every other kept
    segment (not just its immediate predecessor), so the (2, 0) pair is
    checked and the duplicate at position 2 is removed. Equal-duration ties
    keep the first occurrence (``dur_i >= dur_j`` removes ``i``).

    The pair sits 1.0 s apart, inside ``_EXACT_DUPLICATE_MAX_GAP_S``. This test
    originally placed them 8 s apart, which made it assert the issue #487
    data-loss behaviour — see the sibling test below for that boundary.
    """
    seg0 = _segment(0.0, 2.0, "Thank you very much everyone.")
    seg1 = _segment(2.0, 2.5, "Completely different filler content here.")
    seg2 = _segment(3.0, 5.0, "Thank you very much everyone.")

    result = deduplicate_segments([seg0, seg1, seg2])

    assert len(result) == 2
    texts = [seg["text"] for seg in result]
    assert texts.count("Thank you very much everyone.") == 1
    assert "Completely different filler content here." in texts


def test_phase2_keeps_a_repeated_short_utterance_far_apart_in_time():
    """Issue #487: a genuine repetition minutes later is NOT a Whisper duplicate.

    The regression this pins: Phase 2's full pairwise scan had no time bound, so
    identical text anywhere in a recording collapsed to one segment. On the
    10-minute boundary fixture that silently deleted 31 words of real speech,
    including three separate "Yeah."s up to 149 s apart.

    Both must survive: same speaker, same word, two distinct utterances.
    """
    first = _segment(10.0, 10.4, "Yeah.")
    middle = _segment(60.0, 63.0, "So the interesting part is how the model behaves.")
    later = _segment(159.0, 159.4, "Yeah.")

    result = deduplicate_segments([first, middle, later])

    assert len(result) == 3, f"a repeated utterance was deleted: {[s['text'] for s in result]}"
    assert [seg["text"] for seg in result].count("Yeah.") == 2


def test_phase2_gap_boundary_is_the_documented_threshold():
    """Just inside the gate collapses; just outside it survives.

    Pins ``_EXACT_DUPLICATE_MAX_GAP_S`` as a real behavioural boundary rather
    than an unread constant, so widening it back toward "match anywhere" fails
    here rather than only on the GPU-marked fixture.
    """
    gap = _EXACT_DUPLICATE_MAX_GAP_S

    inside = deduplicate_segments(
        [_segment(0.0, 1.0, "Right."), _segment(1.0 + gap - 0.1, 2.0 + gap - 0.1, "Right.")]
    )
    outside = deduplicate_segments(
        [_segment(0.0, 1.0, "Right."), _segment(1.0 + gap + 0.1, 2.0 + gap + 0.1, "Right.")]
    )

    assert len(inside) == 1
    assert len(outside) == 2


# ---------------------------------------------------------------------------
# 3b. FIXED: Phase 3 (similar-text) now compares beyond adjacent pairs
# ---------------------------------------------------------------------------


def test_phase3_catches_a_time_overlapping_near_duplicate_two_positions_apart():
    """The fix: a time-overlapping, word-similar near-duplicate is caught the same way.

    Segment 0 ``[0, 10]`` and segment 2 ``[5, 15]`` genuinely overlap in time
    and share 4 of 5 words (Jaccard 0.8, well above the 0.5 gate), which is
    exactly the "He looks jacked" / "He looks jacked, right?" shape Phase 3
    exists to catch. Segment 1 sits between them in ``kept_indices`` (its own
    span ``[2, 50]`` overlaps both neighbours in time but shares no words with
    either, so it triggers no merge on its own). Phase 3 now compares each
    kept segment against every other kept segment, so the (2, 0) pair is
    checked: segment 2 has more text, so segment 0 (the shorter version) is
    removed and segment 2 (the more complete version) survives.
    """
    seg0 = _segment(0.0, 10.0, "he looks jacked right")
    seg_middle = _segment(2.0, 50.0, "zzz filler qqq www content xyz vvv uuu ttt sss")
    seg2 = _segment(5.0, 15.0, "he looks jacked right now")

    words0 = set(seg0["text"].lower().split())
    words2 = set(seg2["text"].lower().split())
    overlap = len(words0 & words2) / len(words0 | words2)
    assert overlap == 0.8, "precondition: the pair really is a near-duplicate"

    result = deduplicate_segments([seg0, seg_middle, seg2])

    assert len(result) == 2
    texts = [seg["text"] for seg in result]
    assert "he looks jacked right" not in texts, "the shorter near-duplicate was removed"
    assert "he looks jacked right now" in texts, "the more complete version survived"
    assert seg_middle["text"] in texts


# ---------------------------------------------------------------------------
# 4. FIXED: no word is lost when a sentence cannot claim it
# ---------------------------------------------------------------------------

_UNMATCHED_WORDS = [
    {"word": "Hello", "start": 100.0, "end": 100.5},
    {"word": "world", "start": 100.5, "end": 101.0},
    {"word": "mismatch", "start": 101.0, "end": 101.5},
    {"word": "foo", "start": 101.5, "end": 102.0},
    {"word": "bar", "start": 102.0, "end": 102.5},
    {"word": "Another", "start": 103.0, "end": 103.5},
    {"word": "sentence", "start": 103.5, "end": 104.0},
    {"word": "follows", "start": 104.0, "end": 104.5},
    {"word": "nicely", "start": 104.5, "end": 105.0},
    {"word": "today", "start": 105.0, "end": 105.5},
]


def _unmatched_word_segment() -> dict[str, Any]:
    return _segment(
        100.0,
        110.0,
        "Hello world foo bar. Another sentence follows nicely today.",
        words=[dict(w) for w in _UNMATCHED_WORDS],
    )


def test_assign_words_keeps_an_unmatched_word_with_the_sentence_before_it():
    """A word no sentence contains joins the sentence of the word before it, and matching goes on."""
    sentences = ["Hello world foo bar.", "Another sentence follows nicely today."]

    groups = _assign_words_to_sentences(sentences, [dict(w) for w in _UNMATCHED_WORDS])

    assert [[w["word"] for w in g] for g in groups] == [
        ["Hello", "world", "mismatch", "foo", "bar"],
        ["Another", "sentence", "follows", "nicely", "today"],
    ]


def test_assign_words_puts_a_leading_unmatched_word_in_the_first_sentence():
    words = [
        {"word": "zzz", "start": 0.0, "end": 0.1},
        {"word": "One.", "start": 0.1, "end": 0.5},
        {"word": "Two.", "start": 0.5, "end": 0.9},
    ]

    groups = _assign_words_to_sentences(["One.", "Two."], words)

    assert [[w["word"] for w in g] for g in groups] == [["zzz", "One."], ["Two."]]


def test_assign_words_keeps_words_with_no_text():
    words = [
        {"word": "One.", "start": 0.0, "end": 0.4},
        {"word": " ", "start": 0.4, "end": 0.5},
        {"word": "Two.", "start": 0.5, "end": 0.9},
    ]

    groups = _assign_words_to_sentences(["One.", "Two."], words)

    assert [[w["word"] for w in g] for g in groups] == [["One.", " "], ["Two."]]


def test_split_sentences_keeps_every_word_and_its_sentence_timing():
    """The unmatched word no longer truncates the first sentence or blanks the second."""
    result = split_sentences([_unmatched_word_segment()])

    assert [s["text"] for s in result] == [
        "Hello world foo bar.",
        "Another sentence follows nicely today.",
    ]
    assert (result[0]["start"], result[0]["end"]) == (100.0, 102.5)
    assert (result[1]["start"], result[1]["end"]) == (103.0, 105.5)
    assert [w["word"] for s in result for w in s["words"]] == [w["word"] for w in _UNMATCHED_WORDS]


def test_split_sentences_loses_no_word_for_any_mismatch_position():
    """Property: with any one word renamed to something no sentence has, every word is kept once."""
    text = "Dr. Smith went home. He slept soundly. Then he woke up."
    names = text.replace(".", "").split()
    broken_positions = []
    for broken in range(len(names)):
        words = [
            {"word": " QQQ" if i == broken else f" {n}", "start": float(i), "end": i + 0.5}
            for i, n in enumerate(names)
        ]
        seg = _segment(0.0, float(len(names)), text, words=words)

        result = split_sentences([seg])

        kept = [w["start"] for s in result for w in s["words"]]
        if len(result) < 2 or kept != [w["start"] for w in words]:
            broken_positions.append(broken)
        if any(s["start"] > s["end"] for s in result):
            broken_positions.append(broken)

    assert len(names) == 11, "the property must run over every word position"
    assert broken_positions == []


# ---------------------------------------------------------------------------
# 5. FIXED: clamping never inverts a segment or a word
# ---------------------------------------------------------------------------


def test_clamp_leaves_a_segment_wholly_inside_its_predecessor_alone():
    """The reproducer of the inversion: a kept child inside the previous segment.

    Moving its start to the previous end (10.0) put it after its own end (5.0). Its times are
    true, so it keeps them: a contained segment cannot tile, and dropping it would drop words.
    """
    segments = [
        _segment(0.0, 10.0, "first"),
        _segment(2.0, 5.0, "second", words=[{"word": "x", "start": 2.0, "end": 2.5}]),
    ]

    clamped = _clamp_overlapping_timestamps(segments)

    assert clamped == 0
    assert (segments[1]["start"], segments[1]["end"]) == (2.0, 5.0)
    assert (segments[1]["words"][0]["start"], segments[1]["words"][0]["end"]) == (2.0, 2.5)


def test_clamp_measures_overlap_against_the_furthest_end_so_far():
    """After a contained segment the next one is still tiled against the long one before it."""
    segments = [
        _segment(0.0, 10.0, "long"),
        _segment(2.0, 5.0, "inside"),
        _segment(8.0, 12.0, "after"),
    ]

    clamped = _clamp_overlapping_timestamps(segments)

    assert clamped == 1
    assert (segments[2]["start"], segments[2]["end"]) == (10.0, 12.0)


def test_clamp_a_segment_ending_exactly_at_the_previous_end_is_not_collapsed():
    segments = [_segment(0.0, 10.0, "long"), _segment(9.0, 10.0, "tail")]

    assert _clamp_overlapping_timestamps(segments) == 0
    assert (segments[1]["start"], segments[1]["end"]) == (9.0, 10.0)


def test_clamp_moves_a_first_word_that_ends_before_the_new_start_to_a_point_at_it():
    segments = [
        _segment(0.0, 10.0, "first"),
        _segment(
            9.9,
            12.0,
            "second",
            words=[
                {"word": "a", "start": 9.9, "end": 9.95},
                {"word": "b", "start": 10.0, "end": 11.0},
            ],
        ),
    ]

    assert _clamp_overlapping_timestamps(segments) == 1

    assert segments[1]["start"] == 10.0
    first = segments[1]["words"][0]
    assert (first["start"], first["end"]) == (10.0, 10.0)


def test_clamp_never_inverts_a_segment_or_word_for_every_sorted_triple():
    """Property, checked exhaustively on a grid of intervals: any sorted input keeps ``start <= end``
    and every word, and tiles except for segments wholly inside an earlier one."""
    pool = [
        (0.0, 10.0),
        (0.0, 0.0),
        (2.0, 5.0),
        (8.0, 12.0),
        (9.9, 10.0),
        (9.9, 10.5),
        (10.0, 11.0),
    ]
    violations = []
    checked = 0
    for triple in itertools.product(pool, repeat=3):
        checked += 1
        segments = []
        for start, end in sorted(triple):
            words = [
                {"word": "a", "start": start, "end": min(end, start + 0.05)},
                {"word": "b", "start": min(end, start + 0.1), "end": end},
            ]
            segments.append(_segment(start, end, "t", words=words))

        _clamp_overlapping_timestamps(segments)

        furthest = float("-inf")
        for seg in segments:
            inverted = seg["start"] > seg["end"] or any(w["start"] > w["end"] for w in seg["words"])
            tiles = seg["start"] >= furthest or seg["end"] <= furthest
            if inverted or not tiles or len(seg["words"]) != 2:
                violations.append((triple, seg))
            furthest = max(furthest, seg["end"])

    assert checked == len(pool) ** 3
    assert violations == []


def test_clean_segments_never_inverts_the_dedup_contained_reproducer():
    """The case the Rust port found: a 10 s coarse segment covered 25% by a child that stays."""
    raw = [
        _segment(50.0, 60.0, "barely covered coarse segment", words=[]),
        _segment(50.0, 52.5, "only a short child", words=[]),
    ]

    out = clean_segments(raw, enable_sentence_splitting=False)

    assert [s["text"] for s in out] == ["barely covered coarse segment", "only a short child"]
    assert all(s["start"] <= s["end"] for s in out)


# ---------------------------------------------------------------------------
# 6. FIXED: both split paths carry the parent's speaker
# ---------------------------------------------------------------------------


def test_split_carries_the_parents_speaker_with_and_without_word_times():
    text = "Dr. Smith went home. He slept soundly."
    timed = _segment(
        0.0,
        4.0,
        text,
        speaker="SPEAKER_03",
        words=[
            {"word": f" {t}", "start": float(i), "end": i + 0.5} for i, t in enumerate(text.split())
        ],
    )
    untimed = _segment(10.0, 14.0, text, speaker="SPEAKER_03", words=[])

    result = split_sentences([timed, untimed])

    assert len(result) == 4
    assert [s.get("speaker") for s in result] == ["SPEAKER_03"] * 4

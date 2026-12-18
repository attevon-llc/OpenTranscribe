"""Tests for ``app.services.voiceprint_upgrade.audio_segment_utils`` — pure segment-math helpers.

The merge/select/group functions are pure (no I/O), so they get exact-value assertions on
hand-computed boundary cases rather than mocks.
"""

from __future__ import annotations

from typing import Any

from app.services.voiceprint_upgrade.audio_segment_utils import group_segments_by_speaker
from app.services.voiceprint_upgrade.audio_segment_utils import merge_adjacent_segments
from app.services.voiceprint_upgrade.audio_segment_utils import select_top_segments

# ---------------------------------------------------------------------------
# merge_adjacent_segments — pure logic, exact-value boundary cases
# ---------------------------------------------------------------------------


class TestMergeAdjacentSegments:
    def test_empty_list_returns_empty(self):
        assert merge_adjacent_segments([]) == []

    def test_single_segment_returns_equivalent_copy(self):
        segs = [{"start": 1.0, "end": 2.0}]
        result = merge_adjacent_segments(segs)
        assert result == [{"start": 1.0, "end": 2.0}]
        assert result[0] is not segs[0]  # copied, not aliased

    def test_gap_exactly_at_threshold_merges(self):
        """max_gap uses <=, so a gap exactly equal to it must still merge."""
        segs = [{"start": 0.0, "end": 1.0}, {"start": 1.5, "end": 2.0}]
        result = merge_adjacent_segments(segs, max_gap=0.5)
        assert result == [{"start": 0.0, "end": 2.0}]

    def test_gap_just_beyond_threshold_does_not_merge(self):
        segs = [{"start": 0.0, "end": 1.0}, {"start": 1.51, "end": 2.0}]
        result = merge_adjacent_segments(segs, max_gap=0.5)
        assert result == [
            {"start": 0.0, "end": 1.0},
            {"start": 1.51, "end": 2.0},
        ]

    def test_overlapping_segments_merge_to_max_end(self):
        """A negative gap (overlap) must still merge, and the end must be the larger one."""
        segs = [{"start": 0.0, "end": 5.0}, {"start": 2.0, "end": 4.0}]
        result = merge_adjacent_segments(segs, max_gap=0.5)
        assert result == [{"start": 0.0, "end": 5.0}]

    def test_unsorted_input_is_sorted_before_merging(self):
        segs = [{"start": 5.0, "end": 6.0}, {"start": 0.0, "end": 1.0}]
        result = merge_adjacent_segments(segs, max_gap=0.5)
        assert result == [
            {"start": 0.0, "end": 1.0},
            {"start": 5.0, "end": 6.0},
        ]

    def test_chain_merge_across_three_segments(self):
        segs = [
            {"start": 0.0, "end": 1.0},
            {"start": 1.2, "end": 2.0},
            {"start": 2.3, "end": 3.0},
        ]
        result = merge_adjacent_segments(segs, max_gap=0.5)
        assert result == [{"start": 0.0, "end": 3.0}]

    def test_does_not_mutate_original_input(self):
        segs = [{"start": 0.0, "end": 1.0}, {"start": 1.1, "end": 2.0}]
        merge_adjacent_segments(segs, max_gap=0.5)
        assert segs == [{"start": 0.0, "end": 1.0}, {"start": 1.1, "end": 2.0}]


# ---------------------------------------------------------------------------
# select_top_segments — pure logic, exact-value boundary cases
# ---------------------------------------------------------------------------


class TestSelectTopSegments:
    def test_empty_list_returns_empty(self):
        assert select_top_segments([]) == []

    def test_selects_longest_first(self):
        segs = [
            {"start": 0.0, "end": 2.0},  # 2s
            {"start": 10.0, "end": 15.0},  # 5s
            {"start": 20.0, "end": 23.0},  # 3s
        ]
        result = select_top_segments(segs, min_duration=1.0, max_segments=3)
        assert [s["end"] - s["start"] for s in result] == [5.0, 3.0, 2.0]

    def test_filters_segments_below_min_duration(self):
        segs = [
            {"start": 0.0, "end": 0.5},  # 0.5s — below threshold
            {"start": 10.0, "end": 12.0},  # 2s
        ]
        result = select_top_segments(segs, min_duration=1.0, max_segments=5)
        assert result == [{"start": 10.0, "end": 12.0}]

    def test_respects_max_segments_limit(self):
        segs = [{"start": float(i), "end": float(i) + 2.0} for i in range(10)]
        result = select_top_segments(segs, min_duration=0.0, max_segments=3)
        assert len(result) == 3

    def test_all_below_min_duration_returns_empty(self):
        segs = [{"start": 0.0, "end": 0.1}, {"start": 1.0, "end": 1.2}]
        result = select_top_segments(segs, min_duration=5.0, max_segments=5)
        assert result == []

    def test_fewer_segments_than_max_returns_all_qualifying(self):
        segs = [{"start": 0.0, "end": 3.0}, {"start": 10.0, "end": 11.0}]
        result = select_top_segments(segs, min_duration=0.5, max_segments=10)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# group_segments_by_speaker — pure logic
# ---------------------------------------------------------------------------


class TestGroupSegmentsBySpeaker:
    def test_empty_segments_returns_empty_dict(self):
        assert group_segments_by_speaker([], {"SPEAKER_00": 1}) == {}

    def test_groups_multiple_segments_under_same_speaker_id(self):
        segments = [
            {"speaker": "SPEAKER_00", "start": 0.0, "end": 1.0},
            {"speaker": "SPEAKER_01", "start": 1.0, "end": 2.0},
            {"speaker": "SPEAKER_00", "start": 2.0, "end": 3.0},
        ]
        mapping = {"SPEAKER_00": 10, "SPEAKER_01": 20}
        result = group_segments_by_speaker(segments, mapping)
        assert set(result.keys()) == {10, 20}
        assert len(result[10]) == 2
        assert len(result[20]) == 1
        # order preserved within a speaker's group
        assert [s["start"] for s in result[10]] == [0.0, 2.0]

    def test_segment_with_missing_speaker_key_is_skipped(self):
        segments = [{"start": 0.0, "end": 1.0}]
        result = group_segments_by_speaker(segments, {"SPEAKER_00": 1})
        assert result == {}

    def test_segment_with_speaker_absent_from_mapping_is_skipped(self):
        segments = [{"speaker": "SPEAKER_99", "start": 0.0, "end": 1.0}]
        result = group_segments_by_speaker(segments, {"SPEAKER_00": 1})
        assert result == {}

    def test_only_qualifying_segments_end_up_in_the_result(self):
        """Non-emptiness guard for the loop above: a real speaker segment must appear."""
        segments: list[dict[str, Any]] = [
            {"start": 0.0, "end": 1.0},  # skipped: no speaker key
            {"speaker": "SPEAKER_00", "start": 1.0, "end": 2.0},
        ]
        result = group_segments_by_speaker(segments, {"SPEAKER_00": 5})
        assert result != {}
        assert result[5][0]["start"] == 1.0

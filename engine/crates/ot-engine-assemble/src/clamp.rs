//! Timestamp clamping between adjacent segments.

use crate::types::Segment;

/// Makes each segment start no earlier than the furthest end before it, and returns how many were
/// moved.
///
/// After sentence splitting, adjacent segments overlap by 50 to 220 ms because word boundaries are
/// not perfectly sequential; this lets them tile. A segment that does not reach past that end (a
/// kept child wholly inside an earlier segment) is left alone: moving its start would put it
/// after its own end, and it is real speech, so it is neither dropped nor retimed. A moved
/// segment's first word is moved too when it starts before the new segment start, and its end
/// with it when that would leave the word ending before it starts. The segments are expected
/// sorted by start. Every segment keeps `start <= end` that it came with, and so does every word.
pub fn clamp_overlapping_timestamps(segments: &mut [Segment]) -> usize {
    let mut clamped = 0;
    let Some(first) = segments.first() else {
        return 0;
    };
    let mut furthest_end = first.end;
    for segment in segments.iter_mut().skip(1) {
        if segment.start < furthest_end && furthest_end < segment.end {
            segment.start = furthest_end;
            clamped += 1;
            if let Some(word) = segment.words.first_mut()
                && word.start < furthest_end
            {
                word.start = furthest_end;
                word.end = word.end.max(furthest_end);
            }
        }
        furthest_end = furthest_end.max(segment.end);
    }
    clamped
}

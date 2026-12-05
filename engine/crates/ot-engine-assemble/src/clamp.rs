//! Timestamp clamping between adjacent segments.

use crate::types::Segment;

/// Makes each segment start no earlier than the previous one ends, and returns how many were moved.
///
/// After sentence splitting, adjacent segments overlap by 50 to 220 ms because word boundaries are
/// not perfectly sequential; this lets them tile. A moved segment's first word is clamped too when
/// it starts before the new segment start. The segments are expected sorted by start, and a
/// segment lying wholly inside its predecessor ends up with `start > end`, as the Python it ports
/// does.
pub fn clamp_overlapping_timestamps(segments: &mut [Segment]) -> usize {
    let mut clamped = 0;
    for i in 1..segments.len() {
        let prev_end = segments[i - 1].end;
        let current = &mut segments[i];
        if current.start < prev_end {
            current.start = prev_end;
            clamped += 1;
            if let Some(first) = current.words.first_mut()
                && first.start < prev_end
            {
                first.start = prev_end;
            }
        }
    }
    clamped
}

//! The speaker-vector window rule of the v4 embedding migration, ported from
//! `backend/app/services/voiceprint_upgrade/audio_segment_utils.py` (`merge_adjacent_segments`,
//! `select_top_segments`, `center_window`) and `SpeakerEmbeddingService.
//! extract_embeddings_for_segments`, with the constants of `backend/app/core/constants/transcription.py`.
//!
//! For one speaker: merge same-speaker segments whose gap is at most 0.5 s, keep the five longest
//! of at least [`MIN_DURATION_S`], shrink each to at most 10 s around its midpoint, embed each
//! (tiled, see [`crate::tile`]) and average. The spike compares that vector with speakrs'
//! inline centroid of the same speaker.

/// `SPEAKER_SHORT_SEGMENT_MIN_DURATION`: the threshold the migration pipeline passes.
pub const MIN_DURATION_S: f64 = 0.5;

/// Gap up to which adjacent segments merge (`merge_adjacent_segments` default).
pub const MAX_GAP_S: f64 = 0.5;

/// Segments kept per speaker (`select_top_segments(max_segments=5)`).
pub const MAX_SEGMENTS: usize = 5;

/// Longest window embedded per segment.
pub const MAX_WINDOW_S: f64 = 10.0;

/// A time span in seconds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Span {
    /// Start.
    pub start: f64,
    /// End.
    pub end: f64,
}

impl Span {
    /// Length in seconds.
    #[must_use]
    pub fn duration(self) -> f64 {
        self.end - self.start
    }
}

/// Merge spans whose gap is at most `max_gap`; the result is sorted by start.
#[must_use]
pub fn merge_adjacent(spans: &[Span], max_gap: f64) -> Vec<Span> {
    let mut sorted = spans.to_vec();
    sorted.sort_by(|a, b| a.start.total_cmp(&b.start));
    let mut merged: Vec<Span> = Vec::with_capacity(sorted.len());
    for span in sorted {
        match merged.last_mut() {
            Some(previous) if span.start - previous.end <= max_gap => {
                previous.end = previous.end.max(span.end);
            }
            _ => merged.push(span),
        }
    }
    merged
}

/// The `max_segments` longest spans (longest first), then only those of at least `min_duration`.
/// Like the original, the cut to `max_segments` happens before the duration filter.
#[must_use]
pub fn select_top(spans: &[Span], min_duration: f64, max_segments: usize) -> Vec<Span> {
    let mut sorted = spans.to_vec();
    sorted.sort_by(|a, b| b.duration().total_cmp(&a.duration()));
    sorted
        .into_iter()
        .take(max_segments)
        .filter(|s| s.duration() >= min_duration)
        .collect()
}

/// Shrink a span to at most `max_duration` seconds around its midpoint.
#[must_use]
pub fn center_window(span: Span, max_duration: f64) -> Span {
    let duration = span.duration();
    if duration <= max_duration {
        return span;
    }
    let start = span.start + (duration - max_duration) / 2.0;
    Span {
        start,
        end: start + max_duration,
    }
}

/// The windows the migration embeds for one speaker's segments.
#[must_use]
pub fn windows_for_speaker(segments: &[Span], max_window_s: Option<f64>) -> Vec<Span> {
    let merged = merge_adjacent(segments, MAX_GAP_S);
    select_top(&merged, MIN_DURATION_S, MAX_SEGMENTS)
        .into_iter()
        .map(|span| max_window_s.map_or(span, |max| center_window(span, max)))
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn span(start: f64, end: f64) -> Span {
        Span { start, end }
    }

    #[test]
    fn merges_across_gaps_up_to_half_a_second_only() {
        let merged = merge_adjacent(
            &[
                span(5.0, 6.0),
                span(0.0, 1.0),
                span(1.4, 2.0),
                span(2.6, 3.0),
            ],
            0.5,
        );
        assert_eq!(merged, vec![span(0.0, 2.0), span(2.6, 3.0), span(5.0, 6.0)]);
    }

    #[test]
    fn a_contained_span_does_not_shrink_the_merge() {
        assert_eq!(
            merge_adjacent(&[span(0.0, 10.0), span(2.0, 3.0)], 0.5),
            vec![span(0.0, 10.0)]
        );
    }

    #[test]
    fn selection_cuts_to_five_before_filtering_by_duration() {
        let spans: Vec<Span> = (0..7)
            .map(|i| {
                span(
                    f64::from(i) * 100.0,
                    f64::from(i) * 100.0 + 0.1 * f64::from(i + 1),
                )
            })
            .collect();
        // durations 0.1..0.7; top five are 0.7..0.3; those >= 0.5 are 0.7, 0.6, 0.5
        let picked = select_top(&spans, 0.5, 5);
        let durations: Vec<f64> = picked
            .iter()
            .map(|s| (s.duration() * 10.0).round() / 10.0)
            .collect();
        assert_eq!(durations, vec![0.7, 0.6, 0.5]);
    }

    #[test]
    fn long_segments_are_centred_to_ten_seconds() {
        assert_eq!(center_window(span(0.0, 30.0), 10.0), span(10.0, 20.0));
        assert_eq!(center_window(span(0.0, 4.0), 10.0), span(0.0, 4.0));
    }

    #[test]
    fn the_full_rule_for_one_speaker() {
        let segments = [
            span(0.0, 1.0),
            span(1.3, 2.0),
            span(50.0, 80.0),
            span(90.0, 90.2),
        ];
        let windows = windows_for_speaker(&segments, Some(MAX_WINDOW_S));
        assert_eq!(windows, vec![span(60.0, 70.0), span(0.0, 2.0)]);
    }
}

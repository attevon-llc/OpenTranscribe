//! The S2 timing-snap variant: move word boundaries onto the diarizer's speech edges when they
//! are within a tolerance (± 80 ms in the plan), then let the scorers say whether the median
//! start error improves.

use crate::hyp::HypWord;

/// Plan value for the snap window, in seconds.
pub const DEFAULT_TOLERANCE_S: f64 = 0.080;

/// What a snap pass changed.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq)]
pub struct SnapStats {
    /// Words considered (those with both times).
    pub words: usize,
    /// Starts moved onto a speech-segment start.
    pub starts_snapped: usize,
    /// Ends moved onto a speech-segment end.
    pub ends_snapped: usize,
}

fn nearest(edges: impl Iterator<Item = f64>, at: f64, tolerance: f64) -> Option<f64> {
    edges
        .filter(|edge| (edge - at).abs() <= tolerance)
        .min_by(|a, b| (a - at).abs().total_cmp(&(b - at).abs()))
}

/// Snaps each word start to the nearest speech-segment start and each word end to the nearest
/// speech-segment end within `tolerance` seconds. A snap that would make a word end before it
/// starts is skipped. `speech` holds `(start, end)` pairs in seconds.
pub fn snap_to_speech_edges(
    words: &mut [HypWord],
    speech: &[(f64, f64)],
    tolerance: f64,
) -> SnapStats {
    let mut stats = SnapStats::default();
    for word in words {
        let (Some(start), Some(end)) = (word.start, word.end) else {
            continue;
        };
        stats.words += 1;
        let new_start = nearest(speech.iter().map(|s| s.0), start, tolerance).unwrap_or(start);
        let new_end = nearest(speech.iter().map(|s| s.1), end, tolerance).unwrap_or(end);
        if new_start < new_end {
            stats.starts_snapped += usize::from(new_start != start);
            stats.ends_snapped += usize::from(new_end != end);
            word.start = Some(new_start);
            word.end = Some(new_end);
        }
    }
    stats
}

#[cfg(test)]
mod tests {
    use super::*;

    fn word(start: Option<f64>, end: Option<f64>) -> HypWord {
        HypWord {
            w: "x".into(),
            start,
            end,
            speaker: None,
            p: None,
        }
    }

    #[test]
    fn boundaries_within_tolerance_snap_and_others_stay() {
        let speech = [(1.0, 2.0), (3.0, 4.0)];
        let mut words = vec![
            word(Some(1.05), Some(1.5)),
            word(Some(1.5), Some(2.04)),
            word(Some(3.3), Some(3.9)),
        ];
        let stats = snap_to_speech_edges(&mut words, &speech, DEFAULT_TOLERANCE_S);
        assert_eq!(words[0].start, Some(1.0));
        assert_eq!(words[1].end, Some(2.0));
        assert_eq!((words[2].start, words[2].end), (Some(3.3), Some(3.9)));
        assert_eq!(
            stats,
            SnapStats {
                words: 3,
                starts_snapped: 1,
                ends_snapped: 1
            }
        );
    }

    #[test]
    fn untimed_words_are_skipped_and_inversions_refused() {
        let mut words = vec![word(None, Some(1.0)), word(Some(1.02), Some(1.04))];
        let stats = snap_to_speech_edges(&mut words, &[(1.0, 1.0)], 0.080);
        assert_eq!(words[0].start, None);
        assert_eq!(words[1].start, Some(1.02));
        assert_eq!(stats.words, 1);
    }
}

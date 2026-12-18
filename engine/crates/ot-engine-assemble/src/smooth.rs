//! Boundary smoothing: collapse the 1-3 word wrong-speaker islands diarization leaves at turn
//! boundaries.
//!
//! Interval boundaries are quantised (about 200 to 250 ms), so a word straddling a turn goes to
//! whichever side wins on that one word, and resegmentation then splits on the wrong label. This
//! runs after speaker assignment and before resegmentation. Phase 1 collapses a short island
//! flanked by two longer runs of the same other speaker with no real pause at either seam;
//! phase 2 (when `margin_threshold > 0`) also collapses a longer island whose every word has a
//! small overlap margin.

use crate::types::Segment;

/// The boundary smoother's settings (the `engine.boundary_*` system settings).
#[derive(Debug, Clone, PartialEq)]
pub struct SmoothingConfig {
    /// Master switch, read by [`crate::finalize_segments`].
    pub enabled: bool,
    /// Longest island, in words, that phase 1 collapses.
    pub max_island_words: usize,
    /// Longest island, in seconds, that is collapsed at all.
    pub max_island_duration: f64,
    /// Each flanking same-speaker run must be at least this many words.
    pub min_flank_words: usize,
    /// A silence longer than this at either seam makes the island a real turn.
    pub min_silent_gap: f64,
    /// Phase 2: collapse a longer island whose words all have a margin at or below this; 0 turns
    /// phase 2 off.
    pub margin_threshold: f64,
}

impl Default for SmoothingConfig {
    fn default() -> Self {
        Self {
            enabled: true,
            max_island_words: 3,
            max_island_duration: 1.5,
            min_flank_words: 3,
            min_silent_gap: 0.4,
            margin_threshold: 0.0,
        }
    }
}

/// A maximal run of words with one speaker: `[start, end)` indices into the flat word list.
struct Run {
    start: usize,
    end: usize,
}

impl Run {
    fn len(&self) -> usize {
        self.end - self.start
    }
}

/// Position of a word in the segments: `(segment, word)`.
type WordAt = (usize, usize);

/// Collapses short wrong-speaker islands in the word labels, in place.
///
/// Islands are found on the labels as they were before any collapse, so one collapse never
/// changes how the next island is judged. Running it again on its own output changes nothing.
pub(crate) fn smooth_word_speakers(segments: &mut [Segment], cfg: &SmoothingConfig) {
    let at: Vec<WordAt> = segments
        .iter()
        .enumerate()
        .flat_map(|(s, seg)| {
            seg.words
                .iter()
                .enumerate()
                .filter(|(_, w)| w.speaker.is_some())
                .map(move |(k, _)| (s, k))
        })
        .collect();
    if at.len() < 3 {
        return;
    }
    let mut speakers = Vec::with_capacity(at.len());
    let mut starts = Vec::with_capacity(at.len());
    let mut ends = Vec::with_capacity(at.len());
    let mut margins = Vec::with_capacity(at.len());
    for &(s, k) in &at {
        let word = &segments[s].words[k];
        speakers.push(word.speaker.clone().unwrap_or_default());
        starts.push(word.start);
        ends.push(word.end);
        margins.push(word.overlap_margin);
    }

    let runs = runs_of(&speakers);
    for r in 1..runs.len().saturating_sub(1) {
        let (left, island, right) = (&runs[r - 1], &runs[r], &runs[r + 1]);
        let flank = &speakers[left.start];
        if *flank != speakers[right.start] || *flank == speakers[island.start] {
            continue;
        }
        if left.len() < cfg.min_flank_words || right.len() < cfg.min_flank_words {
            continue;
        }
        // A pause at either seam is evidence of a true turn or backchannel.
        if starts[island.start] - ends[left.end - 1] > cfg.min_silent_gap
            || starts[right.start] - ends[island.end - 1] > cfg.min_silent_gap
        {
            continue;
        }
        let duration = ends[island.end - 1] - starts[island.start];
        let short = island.len() <= cfg.max_island_words && duration <= cfg.max_island_duration;
        let disputed = cfg.margin_threshold > 0.0
            && duration <= cfg.max_island_duration
            && margins[island.start..island.end]
                .iter()
                .all(|m| m.unwrap_or(f64::INFINITY) <= cfg.margin_threshold);
        if short || disputed {
            for &(s, k) in &at[island.start..island.end] {
                segments[s].words[k].speaker = Some(flank.clone());
            }
        }
    }
}

/// Maximal runs of equal labels.
fn runs_of(speakers: &[String]) -> Vec<Run> {
    let mut runs = Vec::new();
    let mut start = 0;
    while start < speakers.len() {
        let mut end = start;
        while end < speakers.len() && speakers[end] == speakers[start] {
            end += 1;
        }
        runs.push(Run { start, end });
        start = end;
    }
    runs
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::Word;

    fn labelled(speakers: &[&str]) -> Vec<Segment> {
        let words = speakers
            .iter()
            .enumerate()
            .map(|(i, s)| {
                let mut w = Word::new(format!(" w{i}"), i as f64 * 0.5, i as f64 * 0.5 + 0.5, 1.0);
                w.speaker = Some((*s).to_owned());
                w
            })
            .collect();
        vec![Segment::new("t", 0.0, speakers.len() as f64, words)]
    }

    fn labels(segments: &[Segment]) -> Vec<&str> {
        segments[0]
            .words
            .iter()
            .filter_map(|w| w.speaker.as_deref())
            .collect()
    }

    #[test]
    fn a_two_word_island_between_long_runs_of_one_speaker_collapses() {
        let mut segments = labelled(&["A", "A", "A", "B", "B", "A", "A", "A"]);
        smooth_word_speakers(&mut segments, &SmoothingConfig::default());
        assert_eq!(labels(&segments), ["A"; 8]);
    }

    #[test]
    fn short_flanks_are_left_alone() {
        let mut segments = labelled(&["A", "A", "B", "A", "A"]);
        smooth_word_speakers(&mut segments, &SmoothingConfig::default());
        assert_eq!(labels(&segments), ["A", "A", "B", "A", "A"]);
    }

    #[test]
    fn a_second_island_is_judged_on_the_labels_before_any_collapse() {
        // Collapsing the first island would join the runs on both sides of the second, but the
        // second is judged on the original runs: its left flank is a single word.
        let mut segments = labelled(&["A", "A", "A", "B", "A", "B", "A", "A", "A"]);
        smooth_word_speakers(&mut segments, &SmoothingConfig::default());
        assert_eq!(
            labels(&segments),
            ["A", "A", "A", "B", "A", "B", "A", "A", "A"]
        );
    }

    #[test]
    fn a_long_island_collapses_only_when_every_margin_is_small() {
        let mut segments = labelled(&["A", "A", "A", "B", "B", "B", "B", "A", "A", "A"]);
        let cfg = SmoothingConfig {
            max_island_duration: 5.0,
            margin_threshold: 0.5,
            ..SmoothingConfig::default()
        };
        smooth_word_speakers(&mut segments, &cfg);
        assert_eq!(
            labels(&segments)[3],
            "B",
            "words with no margin are not disputed"
        );
        for w in &mut segments[0].words {
            w.overlap_margin = Some(0.4);
        }
        smooth_word_speakers(&mut segments, &cfg);
        assert_eq!(labels(&segments), ["A"; 10]);
    }
}

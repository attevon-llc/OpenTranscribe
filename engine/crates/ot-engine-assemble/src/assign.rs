//! Speaker assignment: which diarization turn each word or segment belongs to.
//!
//! The Python it ports (`speaker_assigner.assign_speakers`) builds a (queries x turns) overlap
//! matrix in **float32** and multiplies it by a one-hot speaker matrix, so the per-speaker overlap
//! is a float32 sum over that speaker's turns in input order. This port computes each overlap in
//! f64, rounds it to f32 as numpy's `astype` does, and adds the f32 values in turn order. That is
//! the order a single-block BLAS `sgemm` takes; a different BLAS blocking could move a sum by one
//! f32 ulp, which only matters for two speakers whose overlaps agree to that precision.

use std::collections::BTreeSet;

use crate::types::{Granularity, Segment, Turn};

/// The diarization turns indexed for assignment.
struct TurnIndex<'a> {
    turns: &'a [Turn],
    /// Index into the sorted unique speaker labels, per turn.
    speaker_of: Vec<usize>,
    /// The unique speaker labels in code-point order (numpy's `unique` order).
    labels: Vec<&'a str>,
    /// The midpoint of each turn.
    midpoints: Vec<f64>,
}

/// What the overlap of one interval with all turns says.
struct Verdict {
    /// The speaker with the largest overlap; `None` when nothing overlaps.
    speaker: Option<usize>,
    /// Largest minus second-largest per-speaker overlap, in f32 precision.
    margin: f64,
}

impl<'a> TurnIndex<'a> {
    fn new(turns: &'a [Turn]) -> Self {
        let labels: Vec<&str> = turns
            .iter()
            .map(|t| t.speaker.as_str())
            .collect::<BTreeSet<_>>()
            .into_iter()
            .collect();
        let speaker_of = turns
            .iter()
            .map(|t| labels.partition_point(|l| *l < t.speaker.as_str()))
            .collect();
        let midpoints = turns.iter().map(|t| (t.start + t.end) / 2.0).collect();
        Self {
            turns,
            speaker_of,
            labels,
            midpoints,
        }
    }

    /// Per-speaker overlap of `[start, end]` with the turns, summed in f32 in turn order.
    fn overlaps(&self, start: f64, end: f64) -> Vec<f32> {
        let mut sums = vec![0.0_f32; self.labels.len()];
        for (turn, &speaker) in self.turns.iter().zip(&self.speaker_of) {
            let overlap = (end.min(turn.end) - start.max(turn.start)).max(0.0);
            sums[speaker] += overlap as f32;
        }
        sums
    }

    fn judge(&self, start: f64, end: f64) -> Verdict {
        let sums = self.overlaps(start, end);
        let mut best = 0;
        for (k, &sum) in sums.iter().enumerate() {
            if sum > sums[best] {
                best = k;
            }
        }
        Verdict {
            speaker: (sums[best] > 0.0).then_some(best),
            margin: margin_of(&sums, best),
        }
    }

    /// The label of the turn whose midpoint is nearest the middle of `[start, end]`; the first
    /// such turn on a tie.
    fn nearest(&self, start: f64, end: f64) -> &'a str {
        let middle = (start + end) / 2.0;
        let mut best = 0;
        for (k, mid) in self.midpoints.iter().enumerate() {
            if (mid - middle).abs() < (self.midpoints[best] - middle).abs() {
                best = k;
            }
        }
        self.turns[best].speaker.as_str()
    }

    /// The speaker of `[start, end]`: by overlap, else by nearest midpoint.
    fn speaker_for(&self, start: f64, end: f64) -> (String, f64) {
        let verdict = self.judge(start, end);
        let label = match verdict.speaker {
            Some(k) => self.labels[k],
            None => self.nearest(start, end),
        };
        (label.to_owned(), verdict.margin)
    }
}

/// Top-1 minus top-2 of the sums (a repeated maximum counts twice); the only sum when there is
/// one speaker.
fn margin_of(sums: &[f32], best: usize) -> f64 {
    let top = sums[best];
    let second = sums
        .iter()
        .enumerate()
        .filter(|&(k, _)| k != best)
        .map(|(_, &v)| v)
        .fold(None, |acc: Option<f32>, v| {
            Some(acc.map_or(v, |a| a.max(v)))
        });
    f64::from(second.map_or(top, |s| top - s))
}

/// Labels every segment, and every word, with a speaker, in place.
///
/// A segment takes the speaker whose turns overlap it most. Under [`Granularity::Word`] each word
/// takes the speaker who overlaps *it* most and records the overlap margin the boundary smoother
/// uses; under [`Granularity::Segment`] its words inherit the segment's speaker. A segment or word
/// that overlaps no turn takes the speaker of the turn whose midpoint is nearest. With no
/// segments or no turns nothing changes.
pub fn assign_speakers(segments: &mut [Segment], turns: &[Turn], granularity: Granularity) {
    if segments.is_empty() || turns.is_empty() {
        return;
    }
    let index = TurnIndex::new(turns);
    for segment in segments.iter_mut() {
        segment.speaker = Some(index.speaker_for(segment.start, segment.end).0);
        match granularity {
            Granularity::Segment => {
                for word in &mut segment.words {
                    word.speaker.clone_from(&segment.speaker);
                }
            }
            Granularity::Word => {
                for word in &mut segment.words {
                    let (speaker, margin) = index.speaker_for(word.start, word.end);
                    word.speaker = Some(speaker);
                    word.overlap_margin = Some(margin);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::Word;

    fn turn(start: f64, end: f64, speaker: &str) -> Turn {
        Turn {
            start,
            end,
            speaker: speaker.to_owned(),
        }
    }

    fn one_word(start: f64, end: f64) -> Vec<Segment> {
        vec![Segment::new(
            "w",
            start,
            end,
            vec![Word::new(" w", start, end, 1.0)],
        )]
    }

    #[test]
    fn the_word_straddling_a_seam_takes_the_larger_overlap_and_records_the_margin() {
        let turns = [turn(0.0, 5.4, "A"), turn(5.4, 10.0, "B")];
        let mut segments = one_word(5.0, 6.0);
        assign_speakers(&mut segments, &turns, Granularity::Word);
        let word = &segments[0].words[0];
        assert_eq!(word.speaker.as_deref(), Some("B"));
        assert!((word.overlap_margin.unwrap_or(f64::NAN) - 0.2).abs() < 1e-6);
    }

    #[test]
    fn an_exact_tie_goes_to_the_first_label_in_code_point_order() {
        let turns = [turn(0.0, 1.0, "SPEAKER_2"), turn(1.0, 2.0, "SPEAKER_10")];
        let mut segments = one_word(0.5, 1.5);
        assign_speakers(&mut segments, &turns, Granularity::Word);
        assert_eq!(segments[0].words[0].speaker.as_deref(), Some("SPEAKER_10"));
    }

    #[test]
    fn a_word_in_a_gap_takes_the_nearest_midpoint_and_a_tie_the_first_turn() {
        let turns = [turn(1.0, 2.0, "A"), turn(5.0, 6.0, "B")];
        let mut segments = one_word(3.0, 4.0);
        assign_speakers(&mut segments, &turns, Granularity::Word);
        assert_eq!(segments[0].words[0].speaker.as_deref(), Some("A"));
        assert_eq!(segments[0].words[0].overlap_margin, Some(0.0));
    }

    #[test]
    fn segment_granularity_gives_the_words_the_segment_speaker_and_no_margin() {
        let turns = [turn(0.0, 4.0, "A"), turn(4.0, 20.0, "B")];
        let mut segments = vec![Segment::new(
            "x y",
            0.0,
            10.0,
            vec![
                Word::new(" x", 1.0, 2.0, 1.0),
                Word::new(" y", 8.0, 9.0, 1.0),
            ],
        )];
        assign_speakers(&mut segments, &turns, Granularity::Segment);
        assert_eq!(segments[0].speaker.as_deref(), Some("B"));
        assert!(
            segments[0]
                .words
                .iter()
                .all(|w| w.speaker.as_deref() == Some("B"))
        );
        assert!(segments[0].words.iter().all(|w| w.overlap_margin.is_none()));
    }

    #[test]
    fn one_speaker_margin_is_the_whole_overlap() {
        let mut segments = one_word(1.0, 2.0);
        assign_speakers(&mut segments, &[turn(0.0, 10.0, "A")], Granularity::Word);
        assert_eq!(segments[0].words[0].overlap_margin, Some(1.0));
    }

    #[test]
    fn no_turns_leaves_everything_unassigned() {
        let mut segments = one_word(1.0, 2.0);
        assign_speakers(&mut segments, &[], Granularity::Word);
        assert_eq!(segments[0].speaker, None);
    }
}

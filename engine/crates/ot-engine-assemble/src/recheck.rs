//! Acoustic re-check of short words' speakers (issue #193, "backchannel absorption").
//!
//! The boundary smoother cannot fix a short "yeah" or "mm-hmm" by the listening speaker that
//! diarization absorbed into the dominant speaker's segment: it is not an island. This step looks
//! at the audio instead. Each short word that is disputed (a small overlap margin) or lies in an
//! overlap region is embedded, and moves to the speaker whose centroid it matches best when that
//! beats its current speaker by a margin.
//!
//! It only relabels words that exist; it never adds, removes or retimes one. The decision is pure
//! and lives here; embedding the candidate windows needs the speaker model and is done by the
//! caller between [`Recheck::candidates`] and [`Recheck::apply`]. It is the port of
//! `acoustic_recheck` of the Python boundary resolver.

use crate::types::Segment;

/// A word counts as disputed when its overlap margin is at or below this (seconds).
pub(crate) const DISPUTED_MARGIN_S: f64 = 0.05;

/// Context added on each side of a word's window, in seconds.
pub(crate) const WINDOW_PAD_S: f64 = 0.10;

/// Default for [`RecheckConfig::cosine_margin`].
pub(crate) const DEFAULT_COSINE_MARGIN: f64 = 0.05;

/// Default for [`RecheckConfig::max_word_dur`], in seconds.
pub(crate) const DEFAULT_MAX_WORD_DUR_S: f64 = 1.0;

/// The re-check's settings (the `engine.boundary_acoustic_*` system settings).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct RecheckConfig {
    /// How much closer another speaker's centroid must be than the current speaker's to move a
    /// word (cosine).
    pub cosine_margin: f64,
    /// Longest word, in seconds, that is considered.
    pub max_word_dur: f64,
}

impl Default for RecheckConfig {
    fn default() -> Self {
        Self {
            cosine_margin: DEFAULT_COSINE_MARGIN,
            max_word_dur: DEFAULT_MAX_WORD_DUR_S,
        }
    }
}

/// A speaker and the centroid embedding the words are compared with.
#[derive(Debug, Clone, PartialEq)]
pub struct Centroid {
    /// The speaker label.
    pub label: String,
    /// The embedding (any length the words' embeddings share; it is normalised here).
    pub vector: Vec<f32>,
}

/// A stretch of the recording, in seconds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Span {
    /// Start.
    pub start: f64,
    /// End.
    pub end: f64,
}

/// A word to embed: where it is, and the padded window of the recording to embed.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Candidate {
    /// Index of the word's segment.
    pub segment: usize,
    /// Index of the word in the segment.
    pub word: usize,
    /// Start of the window to embed, in seconds.
    pub start: f64,
    /// End of the window to embed, in seconds.
    pub end: f64,
}

/// The re-check of one transcript.
#[derive(Debug, Clone, PartialEq)]
pub struct Recheck {
    centroids: Vec<(String, Vec<f64>)>,
    overlaps: Vec<Span>,
    config: RecheckConfig,
}

impl Recheck {
    /// A re-check against `centroids`, with `overlaps` the regions where speakers overlap.
    /// `None` when fewer than two speakers have a usable centroid: there is nobody to move a word
    /// to.
    #[must_use]
    pub fn new(centroids: &[Centroid], overlaps: &[Span], config: RecheckConfig) -> Option<Self> {
        let centroids: Vec<_> = centroids
            .iter()
            .filter(|c| !c.vector.is_empty())
            .map(|c| (c.label.clone(), unit(&c.vector)))
            .collect();
        (centroids.len() >= 2).then(|| Self {
            centroids,
            overlaps: overlaps.to_vec(),
            config,
        })
    }

    /// The words to embed: short words, at most `max_word_dur` long, that are disputed or inside
    /// an overlap region. A word without a speaker is never a candidate.
    #[must_use]
    pub fn candidates(&self, segments: &[Segment]) -> Vec<Candidate> {
        let mut out = Vec::new();
        for (si, segment) in segments.iter().enumerate() {
            for (wi, word) in segment.words.iter().enumerate() {
                if word.speaker.is_none() || word.end - word.start > self.config.max_word_dur {
                    continue;
                }
                let disputed = word
                    .overlap_margin
                    .is_some_and(|margin| margin <= DISPUTED_MARGIN_S);
                if disputed || self.in_overlap(word.start, word.end) {
                    out.push(Candidate {
                        segment: si,
                        word: wi,
                        start: (word.start - WINDOW_PAD_S).max(0.0),
                        end: word.end + WINDOW_PAD_S,
                    });
                }
            }
        }
        out
    }

    fn in_overlap(&self, start: f64, end: f64) -> bool {
        self.overlaps.iter().any(|o| o.start < end && start < o.end)
    }

    /// Moves each candidate to the speaker whose centroid its embedding (`vectors[i]` for
    /// `candidates[i]`; `None` when it could not be embedded) is closest to, when that beats the
    /// current speaker by the cosine margin. Returns how many words moved.
    pub fn apply(
        &self,
        segments: &mut [Segment],
        candidates: &[Candidate],
        vectors: &[Option<Vec<f32>>],
    ) -> usize {
        let mut moved = 0;
        for (candidate, vector) in candidates.iter().zip(vectors) {
            let Some(vector) = vector else { continue };
            let Some(word) = segments
                .get_mut(candidate.segment)
                .and_then(|s| s.words.get_mut(candidate.word))
            else {
                continue;
            };
            if let Some(label) = self.better_speaker(word.speaker.as_deref(), vector) {
                word.speaker = Some(label.to_owned());
                moved += 1;
            }
        }
        moved
    }

    /// The speaker `vector` belongs to when that is not `current` and beats it by the margin.
    fn better_speaker(&self, current: Option<&str>, vector: &[f32]) -> Option<&str> {
        let embedding = unit(vector);
        let mut best: Option<(&str, f64)> = None;
        let mut current_similarity = -1.0;
        for (label, centroid) in &self.centroids {
            let similarity = cosine(centroid, &embedding)?;
            // The first of equal maxima wins, as numpy's argmax picks it.
            if best.is_none_or(|(_, top)| similarity > top) {
                best = Some((label, similarity));
            }
            if current == Some(label.as_str()) {
                current_similarity = similarity;
            }
        }
        let (label, similarity) = best?;
        (current != Some(label) && similarity - current_similarity >= self.config.cosine_margin)
            .then_some(label)
    }
}

/// `v / |v|` in f64; a vector with no length stays as it is (all zeros compares as 0).
fn unit(v: &[f32]) -> Vec<f64> {
    let wide: Vec<f64> = v.iter().map(|x| f64::from(*x)).collect();
    let norm = wide.iter().map(|x| x * x).sum::<f64>().sqrt();
    if norm > 0.0 && norm.is_finite() {
        wide.into_iter().map(|x| x / norm).collect()
    } else {
        wide
    }
}

/// The dot product of two unit vectors; `None` when they differ in length or the result is not
/// finite (the word is then left alone).
fn cosine(a: &[f64], b: &[f64]) -> Option<f64> {
    if a.len() != b.len() {
        return None;
    }
    let dot: f64 = a.iter().zip(b).map(|(x, y)| x * y).sum();
    dot.is_finite().then_some(dot)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::Word;

    fn word(text: &str, start: f64, end: f64, speaker: &str, margin: Option<f64>) -> Word {
        let mut w = Word::new(text, start, end, 1.0);
        w.speaker = Some(speaker.to_owned());
        w.overlap_margin = margin;
        w
    }

    fn one_segment(words: Vec<Word>) -> Vec<Segment> {
        vec![Segment::new("", 0.0, 100.0, words)]
    }

    fn centroids() -> Vec<Centroid> {
        vec![
            Centroid {
                label: "A".into(),
                vector: vec![1.0, 0.0],
            },
            Centroid {
                label: "B".into(),
                vector: vec![0.0, 1.0],
            },
        ]
    }

    /// The whole step with `embed` standing in for the speaker model, as the Python
    /// `acoustic_recheck(words, centroids, embed_fn, ...)` ran it.
    fn run(
        segments: &mut [Segment],
        overlaps: &[Span],
        config: RecheckConfig,
        embed: impl Fn(f64, f64) -> Option<Vec<f32>>,
    ) -> usize {
        let Some(recheck) = Recheck::new(&centroids(), overlaps, config) else {
            return 0;
        };
        let candidates = recheck.candidates(segments);
        let vectors: Vec<_> = candidates.iter().map(|c| embed(c.start, c.end)).collect();
        recheck.apply(segments, &candidates, &vectors)
    }

    fn speaker(segments: &[Segment], word: usize) -> Option<&str> {
        segments[0].words[word].speaker.as_deref()
    }

    #[test]
    fn reassigns_an_absorbed_backchannel() {
        // The short "yeah" is labelled A, sits in an overlap region, and sounds like B.
        let mut segments = one_segment(vec![
            word("talking", 0.0, 2.0, "A", None),
            word("yeah", 5.0, 5.3, "A", None),
        ]);
        let overlaps = [Span {
            start: 5.0,
            end: 5.4,
        }];
        let moved = run(
            &mut segments,
            &overlaps,
            RecheckConfig::default(),
            |s, _| {
                Some(if s > 4.0 && s < 6.0 {
                    vec![0.0, 1.0]
                } else {
                    vec![1.0, 0.0]
                })
            },
        );
        assert_eq!(moved, 1);
        assert_eq!(speaker(&segments, 1), Some("B"));
        assert_eq!(speaker(&segments, 0), Some("A"), "a long word is untouched");
        assert_eq!(segments[0].words.len(), 2, "no word is added or dropped");
    }

    #[test]
    fn no_change_when_the_label_is_already_right() {
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "A", Some(0.0))]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![1.0, 0.0])
        });
        assert_eq!(moved, 0);
        assert_eq!(speaker(&segments, 0), Some("A"));
    }

    #[test]
    fn a_confident_word_outside_an_overlap_is_not_a_candidate() {
        let mut segments = one_segment(vec![word("word", 5.0, 5.3, "A", Some(1.0))]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![0.0, 1.0])
        });
        assert_eq!(moved, 0);
        assert_eq!(speaker(&segments, 0), Some("A"));
    }

    #[test]
    fn nothing_happens_without_two_centroids() {
        assert_eq!(Recheck::new(&[], &[], RecheckConfig::default()), None);
        assert_eq!(
            Recheck::new(&centroids()[..1], &[], RecheckConfig::default()),
            None
        );
    }

    #[test]
    fn a_word_longer_than_max_word_dur_is_never_a_candidate() {
        let mut segments = one_segment(vec![word("however", 5.0, 7.0, "A", Some(0.0))]);
        let overlaps = [Span {
            start: 5.0,
            end: 7.0,
        }];
        let moved = run(
            &mut segments,
            &overlaps,
            RecheckConfig::default(),
            |_, _| Some(vec![0.0, 1.0]),
        );
        assert_eq!(moved, 0);
        assert_eq!(speaker(&segments, 0), Some("A"));
    }

    #[test]
    fn a_word_exactly_max_word_dur_long_is_a_candidate() {
        let mut segments = one_segment(vec![word("well", 5.0, 6.0, "A", Some(0.0))]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![0.0, 1.0])
        });
        assert_eq!(moved, 1);
    }

    #[test]
    fn the_cosine_margin_must_be_met() {
        // Closer to B by 0.2 (0.6 against 0.4 after normalising to unit length).
        let config = |cosine_margin| RecheckConfig {
            cosine_margin,
            ..RecheckConfig::default()
        };
        let slightly_b = || Some(vec![0.4_f32, 0.6]);
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "A", Some(0.0))]);
        assert_eq!(run(&mut segments, &[], config(0.5), |_, _| slightly_b()), 0);
        assert_eq!(speaker(&segments, 0), Some("A"));
        assert_eq!(
            run(&mut segments, &[], config(0.05), |_, _| slightly_b()),
            1
        );
        assert_eq!(speaker(&segments, 0), Some("B"));
    }

    #[test]
    fn an_overlap_that_only_touches_the_word_does_not_count() {
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "A", Some(1.0))]);
        let touching = [
            Span {
                start: 4.0,
                end: 5.0,
            },
            Span {
                start: 5.3,
                end: 6.0,
            },
        ];
        let moved = run(
            &mut segments,
            &touching,
            RecheckConfig::default(),
            |_, _| Some(vec![0.0, 1.0]),
        );
        assert_eq!(moved, 0);
    }

    #[test]
    fn a_word_with_no_margin_is_not_disputed() {
        // Python: a missing margin is infinity.
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "A", None)]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![0.0, 1.0])
        });
        assert_eq!(moved, 0);
    }

    #[test]
    fn the_window_is_padded_and_never_starts_before_zero() {
        let recheck = Recheck::new(&centroids(), &[], RecheckConfig::default()).expect("two");
        let segments = one_segment(vec![
            word("uh", 0.04, 0.3, "A", Some(0.0)),
            word("yeah", 5.0, 5.3, "A", Some(0.0)),
        ]);
        let got = recheck.candidates(&segments);
        let first = got.first().expect("a candidate");
        assert_eq!((first.segment, first.word), (0, 0));
        assert!(first.start.abs() < 1e-12 && (first.end - 0.4).abs() < 1e-12);
        let second = got.get(1).expect("a candidate");
        assert!((second.start - 4.9).abs() < 1e-12 && (second.end - 5.4).abs() < 1e-12);
    }

    #[test]
    fn a_word_that_could_not_be_embedded_keeps_its_speaker() {
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "A", Some(0.0))]);
        assert_eq!(
            run(&mut segments, &[], RecheckConfig::default(), |_, _| None),
            0
        );
        assert_eq!(speaker(&segments, 0), Some("A"));
    }

    #[test]
    fn a_word_whose_speaker_has_no_centroid_moves_to_the_best_match() {
        // Python: the current similarity is -1 when the label has no centroid.
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "SPEAKER_X", Some(0.0))]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![1.0, 0.0])
        });
        assert_eq!(moved, 1);
        assert_eq!(speaker(&segments, 0), Some("A"));
    }

    #[test]
    fn a_word_without_a_speaker_is_not_a_candidate() {
        let mut w = Word::new("yeah", 5.0, 5.3, 1.0);
        w.overlap_margin = Some(0.0);
        let recheck = Recheck::new(&centroids(), &[], RecheckConfig::default()).expect("two");
        assert!(recheck.candidates(&one_segment(vec![w])).is_empty());
    }

    #[test]
    fn an_embedding_of_another_length_is_ignored() {
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "A", Some(0.0))]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![0.0, 1.0, 0.0])
        });
        assert_eq!(moved, 0);
    }

    #[test]
    fn the_first_centroid_wins_a_tie() {
        // numpy argmax returns the first maximum.
        let mut segments = one_segment(vec![word("yeah", 5.0, 5.3, "C", Some(0.0))]);
        let moved = run(&mut segments, &[], RecheckConfig::default(), |_, _| {
            Some(vec![1.0, 1.0])
        });
        assert_eq!(moved, 1);
        assert_eq!(speaker(&segments, 0), Some("A"));
    }
}

//! A segment cut into chunks no longer than the aligner's limit
//! (`docs/design/v080_alignment_flag_plan.md` section 2.3).
//!
//! WhisperX aligns one whole segment per pass. A segment longer than the limit is cut between
//! words, at the midpoint of the Whisper (DTW) gap where the next word would carry the chunk past
//! the limit. Chunks are aligned independently, so an alignment error stays inside its chunk.

use std::ops::Range;

/// One chunk: its time span on the file timeline and the words it holds.
#[derive(Debug, Clone, PartialEq)]
pub struct Chunk {
    /// Start, seconds.
    pub start_s: f64,
    /// End, seconds.
    pub end_s: f64,
    /// The segment's words in this chunk.
    pub words: Range<usize>,
}

/// The chunks of a segment `[start_s, end_s)` whose words carry Whisper times `(start, end)`,
/// each at most `max_s` long unless a single word is longer.
#[must_use]
pub fn chunks(start_s: f64, end_s: f64, words: &[(f64, f64)], max_s: f64) -> Vec<Chunk> {
    let mut out = Vec::new();
    if words.is_empty() {
        return out;
    }
    let (mut from, mut t0) = (0, start_s);
    for k in 0..words.len() - 1 {
        let next_end = words[k + 1].1.max(words[k + 1].0);
        if next_end - t0 > max_s {
            let cut = f64::midpoint(words[k].1, words[k + 1].0).clamp(t0, end_s);
            out.push(Chunk {
                start_s: t0,
                end_s: cut,
                words: from..k + 1,
            });
            (from, t0) = (k + 1, cut);
        }
    }
    out.push(Chunk {
        start_s: t0,
        end_s: end_s.max(t0),
        words: from..words.len(),
    });
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_short_segment_is_one_chunk() {
        let got = chunks(1.0, 6.0, &[(1.2, 2.0), (2.5, 5.5)], 10.0);
        assert_eq!(
            got,
            vec![Chunk {
                start_s: 1.0,
                end_s: 6.0,
                words: 0..2
            }]
        );
    }

    #[test]
    fn a_long_segment_is_cut_at_gap_midpoints() {
        let words = [
            (0.0, 3.0),
            (3.2, 6.0),
            (6.4, 9.0),
            (9.6, 12.0),
            (12.2, 14.0),
        ];
        let got = chunks(0.0, 14.5, &words, 7.0);
        assert_eq!(
            got,
            vec![
                Chunk {
                    start_s: 0.0,
                    end_s: 6.2,
                    words: 0..2
                },
                Chunk {
                    start_s: 6.2,
                    end_s: 12.1,
                    words: 2..4
                },
                Chunk {
                    start_s: 12.1,
                    end_s: 14.5,
                    words: 4..5
                },
            ]
        );
        for c in &got {
            assert!(c.end_s - c.start_s <= 7.0, "{c:?}");
        }
    }

    #[test]
    fn a_word_longer_than_the_limit_is_its_own_chunk() {
        let got = chunks(0.0, 30.0, &[(0.0, 1.0), (1.0, 25.0), (25.0, 30.0)], 10.0);
        let words: Vec<_> = got.iter().map(|c| c.words.clone()).collect();
        assert_eq!(words, vec![0..1, 1..2, 2..3]);
    }

    #[test]
    fn no_words_no_chunks() {
        assert!(chunks(0.0, 1.0, &[], 10.0).is_empty());
    }
}

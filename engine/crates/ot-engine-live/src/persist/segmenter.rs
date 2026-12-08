//! Frames to segments: cuts the session's PCM into `segment_samples` pieces at their place in
//! session time.
//!
//! A segment is cut short only at the session's end or at a gap. A gap of at most
//! [`MAX_FILL_SAMPLES`] is filled with silence inside the segment, so jitter does not make a
//! segment per frame; a longer one becomes a [`Piece::Gap`] and the next segment starts at the
//! frame's own first sample. Time is never shifted: every sample keeps its index.

use bytes::Bytes;

use crate::protocol::SAMPLE_RATE;

/// The longest gap filled with silence inside a segment (1 s); a longer one is a hole.
pub(super) const MAX_FILL_SAMPLES: u64 = SAMPLE_RATE as u64;

/// The silence a short gap is filled with.
static SILENCE: [i16; MAX_FILL_SAMPLES as usize] = [0; MAX_FILL_SAMPLES as usize];

/// What the segmenter hands on, in time order.
#[derive(Debug, Clone, PartialEq, Eq)]
pub(super) enum Piece {
    /// A segment: raw s16le starting at session sample `first`.
    Pcm {
        /// Sample index of its first sample.
        first: u64,
        /// The samples, s16le.
        pcm: Bytes,
    },
    /// A span the session never delivered.
    Gap {
        /// Sample index of its first sample.
        first: u64,
        /// Its length, samples.
        samples: u64,
    },
}

/// One session's segment buffer. Invariant: `buf_first + buf.len() / 2 == end`.
#[derive(Debug)]
pub(super) struct Segmenter {
    segment_samples: usize,
    buf: Vec<u8>,
    buf_first: u64,
    end: u64,
}

impl Segmenter {
    /// A segmenter of `segment_samples`-sample segments (at least 1).
    pub(super) fn new(segment_samples: usize) -> Self {
        let segment_samples = segment_samples.max(1);
        Self {
            segment_samples,
            buf: Vec::with_capacity(segment_samples * 2),
            buf_first: 0,
            end: 0,
        }
    }

    /// The frame `samples` starting at `first`. A span already taken is skipped.
    pub(super) fn push(&mut self, first: u64, samples: &[i16], out: &mut impl FnMut(Piece)) {
        let frame_end = first + samples.len() as u64;
        if frame_end <= self.end {
            return;
        }
        if first > self.end {
            let gap = first - self.end;
            if gap <= MAX_FILL_SAMPLES {
                self.append(&SILENCE[..usize::try_from(gap).unwrap_or(0)], out);
            } else {
                self.cut(out);
                out(Piece::Gap {
                    first: self.end,
                    samples: gap,
                });
                self.end = first;
                self.buf_first = first;
            }
        }
        let skip = usize::try_from(self.end - first.min(self.end)).unwrap_or(usize::MAX);
        self.append(samples.get(skip..).unwrap_or_default(), out);
    }

    /// The session ended: the partial last segment, if any.
    pub(super) fn flush(&mut self, out: &mut impl FnMut(Piece)) {
        self.cut(out);
    }

    fn append(&mut self, mut samples: &[i16], out: &mut impl FnMut(Piece)) {
        while !samples.is_empty() {
            let room = self.segment_samples - self.buf.len() / 2;
            let (now, rest) = samples.split_at(room.min(samples.len()));
            for s in now {
                self.buf.extend_from_slice(&s.to_le_bytes());
            }
            self.end += now.len() as u64;
            samples = rest;
            if self.buf.len() / 2 == self.segment_samples {
                self.cut(out);
            }
        }
    }

    fn cut(&mut self, out: &mut impl FnMut(Piece)) {
        if self.buf.is_empty() {
            return;
        }
        let pcm = std::mem::replace(&mut self.buf, Vec::with_capacity(self.segment_samples * 2));
        out(Piece::Pcm {
            first: self.buf_first,
            pcm: Bytes::from(pcm),
        });
        self.buf_first = self.end;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn run(seg: usize, frames: &[(u64, &[i16])], flush: bool) -> Vec<Piece> {
        let mut s = Segmenter::new(seg);
        let mut out = Vec::new();
        for (first, samples) in frames {
            s.push(*first, samples, &mut |p| out.push(p));
        }
        if flush {
            s.flush(&mut |p| out.push(p));
        }
        out
    }

    fn pcm(first: u64, samples: &[i16]) -> Piece {
        Piece::Pcm {
            first,
            pcm: samples.iter().flat_map(|s| s.to_le_bytes()).collect(),
        }
    }

    #[test]
    fn frames_are_cut_at_the_segment_length_across_frame_boundaries() {
        let out = run(4, &[(0, &[1, 2, 3]), (3, &[4, 5, 6]), (6, &[7])], true);
        assert_eq!(out, [pcm(0, &[1, 2, 3, 4]), pcm(4, &[5, 6, 7])]);
    }

    #[test]
    fn nothing_is_handed_on_before_a_segment_is_full_unless_flushed() {
        assert!(run(4, &[(0, &[1, 2, 3])], false).is_empty());
    }

    #[test]
    fn a_repeated_span_is_skipped() {
        let out = run(8, &[(0, &[1, 2]), (1, &[2, 3]), (0, &[9])], true);
        assert_eq!(out, [pcm(0, &[1, 2, 3])]);
    }

    #[test]
    fn a_short_gap_is_silence_in_place() {
        let out = run(8, &[(0, &[1]), (3, &[9])], true);
        assert_eq!(out, [pcm(0, &[1, 0, 0, 9])]);
    }

    #[test]
    fn a_long_gap_cuts_the_segment_and_the_next_starts_at_the_frame() {
        let after = MAX_FILL_SAMPLES + 2;
        let out = run(1_000_000, &[(0, &[1]), (after, &[9, 8])], true);
        assert_eq!(
            out,
            [
                pcm(0, &[1]),
                Piece::Gap {
                    first: 1,
                    samples: MAX_FILL_SAMPLES + 1
                },
                pcm(after, &[9, 8]),
            ]
        );
    }
}

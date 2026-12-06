//! CTC forced alignment: the most likely path of a known target sequence through a model's
//! per-frame log-probabilities (`docs/design/v080_alignment_flag_plan.md` section 2.2, steps
//! 2-4).
//!
//! A port of `torchaudio.functional.forced_align` (torchaudio 2.11.0,
//! `src/libtorchaudio/forced_align/cpu/compute.cpp`, BSD-2-Clause; API and tutorial:
//! <https://docs.pytorch.org/audio/2.8/tutorials/ctc_forced_alignment_api_tutorial.html>): a
//! Viterbi pass over the CTC lattice of A. Graves et al. (ICML 2006), `S = 2L + 1` states with a
//! blank before, between and after the `L` targets. A state may stay, step to the next state, or
//! skip the blank between two different targets. The reachable-state window, the `f32`
//! arithmetic, the tie rule (the skip only when strictly better than both, then the step only
//! when strictly better than both, else stay) and the final state (the last blank only when
//! strictly better than the last target) are the kernel's, so the path is torchaudio's bit for
//! bit (tests/torchaudio_parity.rs). [`token_spans`] is `torchaudio.functional.merge_tokens`
//! without the scores.

use thiserror::Error;

/// Why a chunk cannot be aligned.
#[derive(Debug, Clone, PartialEq, Eq, Error)]
pub enum CtcError {
    /// No targets.
    #[error("no targets to align")]
    NoTargets,
    /// No frames, or emissions that are not `frames × width`.
    #[error("emissions of {len} values are not {frames} frames of {width}")]
    Shape {
        /// Values given.
        len: usize,
        /// Frames claimed.
        frames: usize,
        /// Columns claimed.
        width: usize,
    },
    /// A target id outside the emissions' columns.
    #[error("target {id} is outside {width} columns")]
    Target {
        /// The id.
        id: u32,
        /// Columns.
        width: usize,
    },
    /// Too few frames for the targets: CTC needs one per target and one more per adjacent
    /// repeat (the blank between them).
    #[error("{frames} frames cannot hold {targets} targets with {repeats} repeats")]
    TooShort {
        /// Frames available.
        frames: usize,
        /// Targets.
        targets: usize,
        /// Adjacent repeats.
        repeats: usize,
    },
}

/// Log-probabilities, `frames × width`, row-major.
#[derive(Debug, Clone, PartialEq)]
pub struct Emissions {
    frames: usize,
    width: usize,
    values: Vec<f32>,
}

impl Emissions {
    /// Wraps `values` as `frames` rows of `width` log-probabilities.
    ///
    /// # Errors
    ///
    /// [`CtcError::Shape`] when the length is not `frames × width` or either is zero.
    pub fn new(values: Vec<f32>, frames: usize, width: usize) -> Result<Self, CtcError> {
        if frames == 0 || width == 0 || values.len() != frames * width {
            return Err(CtcError::Shape {
                len: values.len(),
                frames,
                width,
            });
        }
        Ok(Self {
            frames,
            width,
            values,
        })
    }

    /// `log_softmax` over each frame of raw `logits` (`torch.log_softmax(dim=-1)`), in `f64`
    /// and rounded to `f32`, as WhisperX applies it to the model's output.
    ///
    /// # Errors
    ///
    /// [`CtcError::Shape`] as [`Self::new`].
    pub fn log_softmax(logits: &[f32], width: usize) -> Result<Self, CtcError> {
        let frames = logits.len().checked_div(width).unwrap_or(0);
        let mut values = Vec::with_capacity(logits.len());
        for row in logits.chunks_exact(width.max(1)) {
            let max = row.iter().copied().fold(f32::NEG_INFINITY, f32::max);
            let sum: f64 = row.iter().map(|&x| f64::from(x - max).exp()).sum();
            let log_sum = f64::from(max) + sum.ln();
            values.extend(row.iter().map(|&x| (f64::from(x) - log_sum) as f32));
        }
        Self::new(values, frames, width)
    }

    /// The same emissions with one more column: per frame, the best non-blank log-probability
    /// (WhisperX v3.8.6's wildcard, `emission[:, non_blank_mask].max(dim=1)`).
    #[must_use]
    pub fn with_wildcard(&self, blank: u32) -> Self {
        let width = self.width + 1;
        let mut values = Vec::with_capacity(self.frames * width);
        for row in self.values.chunks_exact(self.width) {
            let best = row
                .iter()
                .enumerate()
                .filter(|&(c, _)| u32::try_from(c).ok() != Some(blank))
                .map(|(_, &v)| v)
                .fold(f32::NEG_INFINITY, f32::max);
            values.extend_from_slice(row);
            values.push(best);
        }
        Self {
            frames: self.frames,
            width,
            values,
        }
    }

    /// Frames.
    #[must_use]
    pub const fn frames(&self) -> usize {
        self.frames
    }

    /// Columns.
    #[must_use]
    pub const fn width(&self) -> usize {
        self.width
    }

    fn at(&self, t: usize, column: u32) -> f32 {
        self.values[t * self.width + column as usize]
    }
}

/// The state of each frame on the best path: even states are blanks, state `2k + 1` is target
/// `k`.
///
/// # Errors
///
/// [`CtcError::NoTargets`], [`CtcError::Target`] for an id outside the emissions, and
/// [`CtcError::TooShort`] when the frames cannot hold the targets.
pub fn forced_align(e: &Emissions, targets: &[u32], blank: u32) -> Result<Vec<usize>, CtcError> {
    let l = targets.len();
    if l == 0 {
        return Err(CtcError::NoTargets);
    }
    if let Some(&id) = targets
        .iter()
        .chain([&blank])
        .find(|&&id| id as usize >= e.width)
    {
        return Err(CtcError::Target { id, width: e.width });
    }
    let t_len = e.frames;
    let s_len = 2 * l + 1;
    let repeats = targets.windows(2).filter(|w| w[0] == w[1]).count();
    if t_len < l + repeats {
        return Err(CtcError::TooShort {
            frames: t_len,
            targets: l,
            repeats,
        });
    }
    let label = |s: usize| {
        if s.is_multiple_of(2) {
            blank
        } else {
            targets[s / 2]
        }
    };
    // Whether target `k` differs from target `k + 1`; past the last target there is no skip.
    let differs_next = |k: usize| k + 1 < l && targets[k] != targets[k + 1];
    let mut prev = vec![f32::NEG_INFINITY; s_len];
    let mut cur = vec![f32::NEG_INFINITY; s_len];
    // back[t * S + s]: 0 stay, 1 step, 2 skip.
    let mut back = vec![0u8; t_len * s_len];
    let mut start = usize::from(t_len == l + repeats);
    let mut end = 2.min(s_len);
    for (s, p) in prev.iter_mut().enumerate().take(end).skip(start) {
        *p = e.at(0, label(s));
    }
    for t in 1..t_len {
        if t_len - t <= l + repeats {
            if !start.is_multiple_of(2) && differs_next(start / 2) {
                start += 1;
            }
            start += 1;
        }
        if t <= l + repeats {
            if end.is_multiple_of(2) && end < 2 * l && targets[end / 2 - 1] != targets[end / 2] {
                end += 1;
            }
            end += 1;
        }
        let end = end.min(s_len);
        cur.fill(f32::NEG_INFINITY);
        let mut first = start;
        if start == 0 {
            cur[0] = prev[0] + e.at(t, blank);
            first = 1;
        }
        for s in first..end {
            let x0 = prev[s];
            let x1 = prev[s - 1];
            let x2 = if !s.is_multiple_of(2) && s != 1 && targets[s / 2] != targets[s / 2 - 1] {
                prev[s - 2]
            } else {
                f32::NEG_INFINITY
            };
            let (best, from) = if x2 > x1 && x2 > x0 {
                (x2, 2)
            } else if x1 > x0 && x1 > x2 {
                (x1, 1)
            } else {
                (x0, 0)
            };
            back[t * s_len + s] = from;
            cur[s] = best + e.at(t, label(s));
        }
        std::mem::swap(&mut prev, &mut cur);
    }
    let mut state = if prev[s_len - 1] > prev[s_len - 2] {
        s_len - 1
    } else {
        s_len - 2
    };
    let mut path = vec![0; t_len];
    for t in (0..t_len).rev() {
        path[t] = state;
        if t > 0 {
            state -= usize::from(back[t * s_len + state]);
        }
    }
    Ok(path)
}

/// The label of each frame of a state path (`torchaudio.functional.forced_align`'s output).
#[must_use]
pub fn labels(path: &[usize], targets: &[u32], blank: u32) -> Vec<u32> {
    path.iter()
        .map(|&s| {
            if s.is_multiple_of(2) {
                blank
            } else {
                targets[s / 2]
            }
        })
        .collect()
}

/// One target's frames: `[start, end)`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TokenSpan {
    /// The target's index.
    pub target: usize,
    /// First frame.
    pub start: usize,
    /// One past the last frame.
    pub end: usize,
}

/// The frames each target occupies on `path`, in order; blanks belong to no span. Every target
/// of a path [`forced_align`] returned has exactly one span.
#[must_use]
pub fn token_spans(path: &[usize]) -> Vec<TokenSpan> {
    let mut spans: Vec<TokenSpan> = Vec::new();
    for (t, &s) in path.iter().enumerate() {
        if s.is_multiple_of(2) {
            continue;
        }
        match spans.last_mut() {
            Some(span) if span.target == s / 2 && span.end == t => span.end = t + 1,
            _ => spans.push(TokenSpan {
                target: s / 2,
                start: t,
                end: t + 1,
            }),
        }
    }
    spans
}

#[cfg(test)]
mod tests {
    use super::*;

    fn emissions(rows: &[&[f32]]) -> Emissions {
        let width = rows[0].len();
        Emissions::new(rows.concat(), rows.len(), width).unwrap()
    }

    #[test]
    fn the_path_follows_the_likeliest_frames() {
        // columns: blank, a, b
        let e = emissions(&[
            &[-0.1, -3.0, -3.0],
            &[-3.0, -0.1, -3.0],
            &[-3.0, -0.1, -3.0],
            &[-0.1, -3.0, -3.0],
            &[-3.0, -3.0, -0.1],
        ]);
        let path = forced_align(&e, &[1, 2], 0).unwrap();
        assert_eq!(path, vec![0, 1, 1, 2, 3]);
        assert_eq!(labels(&path, &[1, 2], 0), vec![0, 1, 1, 0, 2]);
        assert_eq!(
            token_spans(&path),
            vec![
                TokenSpan {
                    target: 0,
                    start: 1,
                    end: 3
                },
                TokenSpan {
                    target: 1,
                    start: 4,
                    end: 5
                }
            ]
        );
    }

    #[test]
    fn a_repeat_needs_a_blank_between() {
        // "aa" over three frames that all say `a`: the middle one must be the blank.
        let e = emissions(&[&[-5.0, -0.1], &[-5.0, -0.1], &[-5.0, -0.1]]);
        assert_eq!(forced_align(&e, &[1, 1], 0).unwrap(), vec![1, 2, 3]);
        let short = emissions(&[&[-5.0, -0.1], &[-5.0, -0.1]]);
        assert_eq!(
            forced_align(&short, &[1, 1], 0),
            Err(CtcError::TooShort {
                frames: 2,
                targets: 2,
                repeats: 1
            })
        );
    }

    #[test]
    fn every_target_gets_one_span_when_frames_are_tight() {
        let e = emissions(&[&[-0.1, -2.0, -2.0], &[-0.1, -2.0, -2.0]]);
        let path = forced_align(&e, &[1, 2], 0).unwrap();
        assert_eq!(path, vec![1, 3]);
        assert_eq!(token_spans(&path).len(), 2);
    }

    #[test]
    fn ties_stay() {
        // Every column equal: the kernel's rule keeps the earliest states as long as it can.
        let row: &[f32] = &[-1.0, -1.0];
        let e = emissions(&[row; 4]);
        assert_eq!(forced_align(&e, &[1], 0).unwrap(), vec![1, 1, 1, 1]);
    }

    #[test]
    fn bad_input_is_refused() {
        let e = emissions(&[&[-1.0, -1.0]]);
        assert_eq!(forced_align(&e, &[], 0), Err(CtcError::NoTargets));
        assert_eq!(
            forced_align(&e, &[2], 0),
            Err(CtcError::Target { id: 2, width: 2 })
        );
        assert!(Emissions::new(vec![0.0; 3], 2, 2).is_err());
    }

    #[test]
    fn log_softmax_normalises_and_the_wildcard_takes_the_best_non_blank() {
        let e = Emissions::log_softmax(&[0.0, 1.0, 2.0, 5.0, 0.0, 0.0], 3).unwrap();
        for row in e.values.chunks_exact(3) {
            let total: f64 = row.iter().map(|v| f64::from(*v).exp()).sum();
            assert!((total - 1.0).abs() < 1e-6);
        }
        let w = e.with_wildcard(0);
        assert_eq!(w.width(), 4);
        assert_eq!(w.at(0, 3), e.at(0, 2));
        // frame 1: the blank is the best column, the wildcard is the best of the others
        assert_eq!(w.at(1, 3), e.at(1, 1));
    }
}

//! The slice of `pyannote.core` that diart's aggregation stands on: `SlidingWindow`,
//! `SlidingWindowFeature.extent` and `crop(mode="loose", fixed=...)`, with the same float
//! expressions so the frame counts, which depend on rounding, come out the same.

use std::ops::Range;

use crate::DiartError;
use crate::frames::Scores;

/// A half-open time span in seconds.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Segment {
    /// Start, seconds.
    pub start: f64,
    /// End, seconds.
    pub end: f64,
}

impl Segment {
    /// `end - start`, as pyannote computes it.
    #[must_use]
    pub fn duration(&self) -> f64 {
        self.end - self.start
    }
}

/// `pyannote.core.SlidingWindow`: frame `i` spans `start + i * step` for `duration`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct SlidingWindow {
    /// Start of frame 0, seconds.
    pub start: f64,
    /// Length of one frame, seconds.
    pub duration: f64,
    /// Distance between two frame starts, seconds.
    pub step: f64,
}

impl SlidingWindow {
    /// Frames that touch no other, `duration` = `step` = `resolution`.
    #[must_use]
    pub fn contiguous(start: f64, resolution: f64) -> Self {
        Self {
            start,
            duration: resolution,
            step: resolution,
        }
    }

    /// `window[i].middle`.
    #[must_use]
    pub fn middle(&self, i: usize) -> f64 {
        let start = self.start + i as f64 * self.step;
        0.5 * (start + (start + self.duration))
    }

    /// `range_to_segment(0, n)`: the first frame is stretched back to the window start.
    #[must_use]
    pub fn extent(&self, n: usize) -> Segment {
        let start = self.start + -0.5 * self.step + 0.5 * self.duration;
        let end = start + n as f64 * self.step;
        Segment {
            start: self.start,
            end,
        }
    }

    /// `crop(focus, mode="loose", fixed=fixed, return_ranges=True)`: the frame range
    /// `i..i + n`, which may reach outside the data.
    fn loose_range(&self, focus: Segment, fixed: f64) -> Range<i64> {
        let first = ((focus.start - self.duration - self.start) / self.step).ceil() as i64;
        let n = ((fixed + self.duration) / self.step).floor() as i64;
        first..first + n
    }
}

/// A window of scores placed on the time axis.
#[derive(Debug, Clone, PartialEq)]
pub struct Buffer {
    scores: Scores,
    window: SlidingWindow,
}

impl Buffer {
    /// Scores whose frames follow `window`.
    ///
    /// # Errors
    ///
    /// [`DiartError::EmptyBuffer`] for a buffer with no frames.
    pub fn new(scores: Scores, window: SlidingWindow) -> Result<Self, DiartError> {
        if scores.frames() == 0 {
            return Err(DiartError::EmptyBuffer);
        }
        Ok(Self { scores, window })
    }

    /// The scores.
    #[must_use]
    pub fn scores(&self) -> &Scores {
        &self.scores
    }

    /// The frame grid.
    #[must_use]
    pub fn window(&self) -> SlidingWindow {
        self.window
    }

    /// `buffer.extent`.
    #[must_use]
    pub fn extent(&self) -> Segment {
        self.window.extent(self.scores.frames())
    }

    /// The frame indices a loose, fixed-duration crop of `focus` reads: any of them may lie
    /// before frame 0 or past the last frame.
    pub(crate) fn crop_range(&self, focus: Segment, fixed: f64) -> Range<i64> {
        self.window.loose_range(focus, fixed)
    }

    /// The row that frame index `i` reads: out-of-range indices repeat the first or last row,
    /// as `SlidingWindowFeature.crop(..., fixed=...)` does.
    pub(crate) fn clamped_row(&self, i: i64) -> &[f64] {
        let last = self.scores.frames() - 1;
        self.scores
            .row(usize::try_from(i).map_or(0, |i| i.min(last)))
    }

    /// The weight of the Hamming window at frame index `i`, clamped the same way.
    pub(crate) fn clamped_hamming(&self, i: i64) -> f64 {
        let last = self.scores.frames() - 1;
        hamming(
            self.scores.frames(),
            usize::try_from(i).map_or(0, |i| i.min(last)),
        )
    }
}

/// `numpy.hamming(m)[k]`: `0.54 + 0.46 cos(pi n / (m - 1))` for `n = 2k + 1 - m`.
fn hamming(m: usize, k: usize) -> f64 {
    if m == 1 {
        return 1.0;
    }
    let n = (2 * k) as f64 + 1.0 - m as f64;
    0.54 + 0.46 * (std::f64::consts::PI * n / (m - 1) as f64).cos()
}

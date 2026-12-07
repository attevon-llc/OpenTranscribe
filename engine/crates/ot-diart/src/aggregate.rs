//! `diart.blocks.aggregation.DelayedAggregation` with the Hamming strategy and loose cropping,
//! the only configuration diart's `SpeakerDiarization` pipeline builds for predictions.
//!
//! Every tick the permuted windows still in the buffer vote on one region, the `step` seconds that
//! end `latency` seconds before the newest window's end, weighted by each window's Hamming
//! window so the middle of a window counts most. The very first window has nothing to vote with:
//! it answers for everything from time 0 to the end of its region.

use std::ops::Range;

use crate::DiartError;
use crate::frames::Scores;
use crate::window::{Buffer, Segment, SlidingWindow};

/// What one aggregation covers.
#[derive(Debug, Clone, PartialEq)]
pub struct Aggregated {
    /// Scores per frame of the region, speakers as in the buffers.
    pub scores: Scores,
    /// Where those frames sit on the time axis.
    pub window: SlidingWindow,
    /// The region they answer for: `[end - latency, end - latency + step]`, or `[0, ..]` for the
    /// first window.
    pub region: Segment,
}

/// The delayed aggregation of one stream.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DelayedAggregation {
    step: f64,
    latency: f64,
    windows: usize,
}

impl DelayedAggregation {
    /// `step` is the shift between windows, `latency` how far behind the newest window's end the
    /// answered region lies; `step <= latency`.
    ///
    /// # Errors
    ///
    /// [`DiartError::Config`] for a non-positive step or a latency below it.
    pub fn new(step: f64, latency: f64) -> Result<Self, DiartError> {
        if step.is_nan() || step <= 0.0 {
            return Err(DiartError::Config {
                name: "step",
                reason: "must be above 0",
            });
        }
        if latency.is_nan() || latency < step {
            return Err(DiartError::Config {
                name: "latency",
                reason: "must be at least the step",
            });
        }
        Ok(Self {
            step,
            latency,
            windows: (latency / step).round() as usize,
        })
    }

    /// `num_overlapping_windows`: how many windows the buffer keeps.
    #[must_use]
    pub fn num_overlapping_windows(&self) -> usize {
        self.windows
    }

    /// Aggregates `buffers` (oldest first, at least one, equal frame counts; the result is as
    /// wide as the widest).
    ///
    /// # Errors
    ///
    /// [`DiartError`] for no buffers or buffers that differ in frame count.
    pub fn aggregate(&self, buffers: &[Buffer]) -> Result<Aggregated, DiartError> {
        let newest = buffers.last().ok_or(DiartError::EmptyBuffer)?.extent();
        let start = newest.end - self.latency;
        let region = Segment {
            start,
            end: start + self.step,
        };
        let scores = hamming_mean(buffers, region)?;
        let window =
            SlidingWindow::contiguous(region.start, region.duration() / scores.frames() as f64);
        let aggregated = Aggregated {
            scores,
            window,
            region,
        };
        if buffers.len() == 1 && newest.start == 0.0 {
            prepend(&buffers[0], aggregated)
        } else {
            Ok(aggregated)
        }
    }
}

/// `HammingWeightedAverageStrategy.aggregate` over `region`. Windows may differ in width when
/// speakers were added between them: a missing column scores 0, as diart's zero-filled columns
/// of speakers not yet heard do.
fn hamming_mean(buffers: &[Buffer], region: Segment) -> Result<Scores, DiartError> {
    let fixed = region.duration();
    let ranges: Vec<Range<i64>> = buffers
        .iter()
        .map(|b| b.crop_range(region, fixed))
        .collect();
    let rows = ranges
        .first()
        .ok_or(DiartError::EmptyBuffer)?
        .clone()
        .count();
    let speakers = buffers
        .iter()
        .map(|b| b.scores().speakers())
        .max()
        .unwrap_or(0);
    for range in &ranges {
        if range.clone().count() != rows {
            return Err(DiartError::Shape {
                what: "cropped rows",
                got: range.clone().count(),
                want: rows,
            });
        }
    }
    let mut values = Vec::with_capacity(rows * speakers);
    for r in 0..rows {
        for s in 0..speakers {
            let (mut weighted, mut weights) = (0.0_f64, 0.0_f64);
            for (b, range) in buffers.iter().zip(&ranges) {
                let index = range.start + r as i64;
                let w = b.clamped_hamming(index);
                weighted += w * b.clamped_row(index).get(s).copied().unwrap_or(0.0);
                weights += w;
            }
            values.push(weighted / weights);
        }
    }
    Scores::new(rows, speakers, values)
}

/// `DelayedAggregation._prepend`: the first window's answer is extended back to time 0 with its
/// own frames, and `region` becomes `[0, region.end]`.
fn prepend(first: &Buffer, aggregated: Aggregated) -> Result<Aggregated, DiartError> {
    let end = aggregated.region.end;
    let whole = Segment { start: 0.0, end };
    let frames = aggregated.scores.frames();
    let speakers = aggregated.scores.speakers();
    let indices: Vec<i64> = first.crop_range(whole, whole.duration()).collect();
    let keep_from = indices.len().checked_sub(frames).ok_or(DiartError::Shape {
        what: "prepended rows",
        got: indices.len(),
        want: frames,
    })?;
    let mut values = Vec::with_capacity(indices.len() * speakers);
    for &i in &indices[..keep_from] {
        values.extend_from_slice(first.clamped_row(i));
    }
    values.extend_from_slice(aggregated.scores.values());
    let scores = Scores::new(indices.len(), speakers, values)?;
    let window = SlidingWindow::contiguous(0.0, end / indices.len() as f64);
    Ok(Aggregated {
        scores,
        window,
        region: whole,
    })
}

//! The per-tick loop of `diart.blocks.diarization.SpeakerDiarization.__call__`, minus the
//! models: given one window's local segmentation and embeddings it clusters, permutes onto
//! global speakers, buffers, aggregates over the delayed region and binarises.

use crate::DiartError;
use crate::aggregate::DelayedAggregation;
use crate::binarize::{Piece, binarize};
use crate::cluster::{ClusterConfig, LocalMap, OnlineClustering};
use crate::frames::{Embeddings, Segmentation};
use crate::window::{Buffer, Segment, SlidingWindow};

/// The settings of one stream's diarizer.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct DiarizerConfig {
    /// The clustering's settings; `tau_active` also binarises the output.
    pub cluster: ClusterConfig,
    /// Seconds between two windows (diart `step`).
    pub step_s: f64,
    /// How far behind the newest window's end the answered region lies (diart `latency`).
    pub latency_s: f64,
    /// Length of one window in seconds (diart `duration`).
    pub window_s: f64,
}

/// What one tick settled.
#[derive(Debug, Clone, PartialEq)]
pub struct TickOutput {
    /// The span of time the pieces answer for. Consecutive ticks tile the time axis.
    pub region: Segment,
    /// Frame length of the aggregated scores, seconds.
    pub resolution: f64,
    /// Speaker segments inside the region (global centre indices).
    pub pieces: Vec<Piece>,
}

/// One stream's online diarizer.
#[derive(Debug, Clone)]
pub struct OnlineDiarizer {
    cfg: DiarizerConfig,
    clustering: OnlineClustering,
    aggregation: DelayedAggregation,
    buffers: Vec<Buffer>,
    /// Where the newest window's local speakers went.
    assignment: Option<LocalMap>,
}

impl OnlineDiarizer {
    /// A diarizer at the start of a stream.
    ///
    /// # Errors
    ///
    /// [`DiartError::Config`] for a setting out of range.
    pub fn new(cfg: DiarizerConfig) -> Result<Self, DiartError> {
        if cfg.window_s.is_nan() || cfg.window_s <= 0.0 {
            return Err(DiartError::Config {
                name: "window_s",
                reason: "must be above 0",
            });
        }
        if cfg.latency_s > cfg.window_s {
            return Err(DiartError::Config {
                name: "latency_s",
                reason: "must not exceed the window",
            });
        }
        Ok(Self {
            clustering: OnlineClustering::new(cfg.cluster)?,
            aggregation: DelayedAggregation::new(cfg.step_s, cfg.latency_s)?,
            buffers: Vec::new(),
            assignment: None,
            cfg,
        })
    }

    /// The clustering, for its centres.
    #[must_use]
    pub fn clustering(&self) -> &OnlineClustering {
        &self.clustering
    }

    /// Which centre each local speaker of the newest window went to; `None` before the first.
    #[must_use]
    pub fn assignment(&self) -> Option<&LocalMap> {
        self.assignment.as_ref()
    }

    /// [`OnlineClustering::merge`]: centre `from` joins centre `into` and is retired. Windows
    /// already buffered keep `from`'s column until they leave the aggregation, so the caller
    /// maps both centres to one speaker (`Labeller::relabel`).
    ///
    /// # Errors
    ///
    /// As [`OnlineClustering::merge`].
    pub fn merge_centers(&mut self, into: usize, from: usize) -> Result<(), DiartError> {
        self.clustering.merge(into, from)
    }

    /// One tick: the window that starts at `window_start` seconds, its local segmentation and
    /// one embedding per local speaker.
    ///
    /// # Errors
    ///
    /// [`DiartError`] from the clustering or the aggregation.
    pub fn step(
        &mut self,
        window_start: f64,
        seg: &Segmentation,
        emb: &Embeddings,
    ) -> Result<TickOutput, DiartError> {
        let map = self.clustering.identify(seg, emb)?;
        let permuted = map.apply(seg);
        self.assignment = Some(map);
        let resolution = self.cfg.window_s / seg.frames() as f64;
        self.buffers.push(Buffer::new(
            permuted,
            SlidingWindow::contiguous(window_start, resolution),
        )?);
        let aggregated = self.aggregation.aggregate(&self.buffers)?;
        if self.buffers.len() == self.aggregation.num_overlapping_windows() {
            self.buffers.remove(0);
        }
        Ok(TickOutput {
            region: aggregated.region,
            resolution: aggregated.window.step,
            pieces: binarize(
                &aggregated.scores,
                &aggregated.window,
                self.cfg.cluster.tau_active,
            ),
        })
    }
}

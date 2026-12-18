//! What the playback service reports, as a trait the server binds to the engine's Prometheus
//! registry (the `DecodeMetrics` pattern of `ot-engine-audio`): the label values are the enums
//! here, never free strings.

use crate::pipeline::Fallback;
use crate::service::BusyReason;

/// Where a session's picture comes from (`ot_engine_playback_sessions_total{path}`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SessionPath {
    /// The source's video packets, copied.
    Copy,
    /// A pipeline with at least one step on the card (NVDEC, `scale_cuda` or NVENC).
    Gpu,
    /// Everything on the CPU, an audio-only rendition included.
    Cpu,
}

/// Sink for the playback metrics.
pub trait PlaybackMetrics: Send + Sync + std::fmt::Debug {
    /// `ot_engine_playback_sessions_total{path}`: a session chose what it renders.
    fn session(&self, path: SessionPath);
    /// `ot_engine_playback_restarts_total`: a session's running job was replaced by one at
    /// another segment (a seek).
    fn restart(&self);
    /// `ot_engine_playback_init_mismatches_total`: a restarted job's init did not match the
    /// stored one, so the job failed.
    fn init_mismatch(&self);
    /// `ot_engine_playback_cache_requests_total{result}`: a segment request found its segment
    /// cached (`hit`) or not.
    fn cache_request(&self, hit: bool);
    /// `ot_engine_playback_cache_evictions_total`: file directories the sweeper evicted.
    fn evicted(&self, files: u64);
    /// `ot_engine_playback_refusals_total{reason}`: a request answered `playback_busy`.
    fn refused(&self, reason: BusyReason);
    /// `ot_engine_playback_gpu_fallbacks_total{reason}`: a session ran a step on the CPU that
    /// the card would have run.
    fn gpu_fallback(&self, reason: Fallback);
}

/// Discards everything. For tests and for callers that have no registry.
#[derive(Debug, Default, Clone, Copy)]
pub(crate) struct NoMetrics;

impl PlaybackMetrics for NoMetrics {
    fn session(&self, _: SessionPath) {}
    fn restart(&self) {}
    fn init_mismatch(&self) {}
    fn cache_request(&self, _: bool) {}
    fn evicted(&self, _: u64) {}
    fn refused(&self, _: BusyReason) {}
    fn gpu_fallback(&self, _: Fallback) {}
}

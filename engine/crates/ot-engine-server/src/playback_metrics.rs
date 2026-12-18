//! The playback metrics written into the engine core's registry: a newtype over
//! [`EngineMetrics`], because neither the trait (`ot-engine-playback`) nor the registry
//! (`ot-engine-core`) lives in this crate (the `gpu_glue::MetricsSink` pattern).

use std::sync::Arc;

use ot_engine_core::metrics::{
    CacheResult, CacheResultLabels, EngineMetrics, PlaybackFallback, PlaybackFallbackLabels,
    PlaybackPath, PlaybackPathLabels, PlaybackRefusal, PlaybackRefusalLabels,
};
use ot_engine_playback::metrics::{PlaybackMetrics, SessionPath};
use ot_engine_playback::pipeline::Fallback;
use ot_engine_playback::service::BusyReason;

/// Playback's counters in the engine's registry.
#[derive(Debug, Clone)]
pub(crate) struct PlaybackSink(pub Arc<EngineMetrics>);

impl PlaybackMetrics for PlaybackSink {
    fn session(&self, path: SessionPath) {
        let path = match path {
            SessionPath::Copy => PlaybackPath::Copy,
            SessionPath::Gpu => PlaybackPath::Gpu,
            SessionPath::Cpu => PlaybackPath::Cpu,
        };
        self.0
            .playback_sessions
            .get_or_create(&PlaybackPathLabels { path })
            .inc();
    }

    fn restart(&self) {
        self.0.playback_restarts.inc();
    }

    fn init_mismatch(&self) {
        self.0.playback_init_mismatches.inc();
    }

    fn cache_request(&self, hit: bool) {
        let result = if hit {
            CacheResult::Hit
        } else {
            CacheResult::Miss
        };
        self.0
            .playback_cache_requests
            .get_or_create(&CacheResultLabels { result })
            .inc();
    }

    fn evicted(&self, files: u64) {
        self.0.playback_cache_evictions.inc_by(files);
    }

    fn refused(&self, reason: BusyReason) {
        let reason = match reason {
            BusyReason::Sessions => PlaybackRefusal::Sessions,
            BusyReason::Disk => PlaybackRefusal::Disk,
            BusyReason::Encoder => PlaybackRefusal::Encoder,
        };
        self.0
            .playback_refusals
            .get_or_create(&PlaybackRefusalLabels { reason })
            .inc();
    }

    fn gpu_fallback(&self, reason: Fallback) {
        let reason = match reason {
            Fallback::NoGpu => PlaybackFallback::NoGpu,
            Fallback::VramRefused => PlaybackFallback::VramRefused,
            Fallback::NoNvdec => PlaybackFallback::NoNvdec,
            Fallback::NvdecLimits => PlaybackFallback::NvdecLimits,
            Fallback::NoNvenc => PlaybackFallback::NoNvenc,
            Fallback::NvencSessions => PlaybackFallback::NvencSessions,
            Fallback::NoScaleCuda => PlaybackFallback::NoScaleCuda,
            Fallback::GpuJobFailed => PlaybackFallback::GpuJobFailed,
        };
        self.0
            .playback_gpu_fallbacks
            .get_or_create(&PlaybackFallbackLabels { reason })
            .inc();
    }
}

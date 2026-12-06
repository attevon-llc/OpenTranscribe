//! What the decode path reports, as a trait the engine core's registry implements.
//!
//! Metric names and label sets are fixed in the Wave 1 plan section 2.5; the label values are
//! the enums here, never free strings.

use std::time::Duration;

use crate::decoder::ContainerKind;
use crate::spool::PcmFormat;

/// The `reason` label of `ot_engine_decode_failures_total`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FailureReason {
    /// The child exited, or died by an unclassified signal.
    Exit,
    /// `RLIMIT_CPU` killed it.
    CpuLimit,
    /// It ran out of its address space.
    MemoryLimit,
    /// The seccomp filter killed it.
    Seccomp,
    /// It was silent for too long.
    Timeout,
    /// It sent a frame the parent refuses.
    Protocol,
}

impl FailureReason {
    /// The label value.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Exit => "exit",
            Self::CpuLimit => "cpu_limit",
            Self::MemoryLimit => "memory_limit",
            Self::Seccomp => "seccomp",
            Self::Timeout => "timeout",
            Self::Protocol => "protocol",
        }
    }
}

/// Sink for the decode metrics.
pub trait DecodeMetrics: Send + Sync {
    /// `ot_engine_decode_failures_total{reason}`.
    fn failure(&self, reason: FailureReason);
    /// `ot_engine_decode_first_audio_seconds{container}`: job accepted until the first block.
    fn first_audio(&self, container: ContainerKind, elapsed: Duration);
    /// `ot_engine_decode_audio_seconds_total` and `..._wall_seconds_total`.
    fn decoded(&self, audio: Duration, wall: Duration);
    /// `ot_engine_decode_read_bytes_total` and `ot_engine_decode_object_bytes_total`.
    fn bytes(&self, read: u64, object: u64);
    /// `ot_engine_host_pcm_bytes{format}`; `delta` is negative when a spool is released.
    fn host_pcm_bytes(&self, format: PcmFormat, delta: i64);
    /// `ot_engine_decode_unreaped_children`: +1 when a child outlives its session, -1 when it is
    /// finally reaped.
    fn unreaped_children(&self, delta: i64);
}

/// Discards everything. For tests and for callers that have no registry.
#[derive(Debug, Default, Clone, Copy)]
pub struct NoMetrics;

impl DecodeMetrics for NoMetrics {
    fn failure(&self, _: FailureReason) {}
    fn first_audio(&self, _: ContainerKind, _: Duration) {}
    fn decoded(&self, _: Duration, _: Duration) {}
    fn bytes(&self, _: u64, _: u64) {}
    fn host_pcm_bytes(&self, _: PcmFormat, _: i64) {}
    fn unreaped_children(&self, _: i64) {}
}

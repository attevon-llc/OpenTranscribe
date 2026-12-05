//! `TransferMeter`: the one counter API every host/device copy site reports through.
//!
//! Pure counters, no CUDA: the GPU crates call it next to each copy they issue (or, for copies
//! issued inside a third-party crate, with [`HostMemory::Upstream`] and the size the crate is
//! known to upload). It feeds `ot_engine_h2d_bytes_total{kind}`,
//! `ot_engine_d2h_bytes_total{kind}`, `ot_engine_pcie_copies_total{direction,stage,memory}`
//! and, when a job is given, that job's `stage_timings.transfer` ([MP §3.11.1], §21 V7).

use std::sync::Arc;

use crate::job::JobMeter;
use crate::metrics::{CopyLabels, EngineMetrics, TransferLabels};
use crate::stage::StageName;

/// What crossed PCIe.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TransferKind {
    /// Audio samples.
    Pcm,
    /// Front-end features (log-mel, fbank).
    Features,
    /// Token ids and timestamps.
    Tokens,
    /// Alignment-head matrices.
    Alignment,
    /// Speaker embeddings.
    Embeddings,
    /// Segmentation posteriors.
    Posteriors,
    /// Anything else.
    Other,
}

impl TransferKind {
    /// Every value.
    pub const ALL: &'static [Self] = &[
        Self::Pcm,
        Self::Features,
        Self::Tokens,
        Self::Alignment,
        Self::Embeddings,
        Self::Posteriors,
        Self::Other,
    ];

    /// The label value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pcm => "pcm",
            Self::Features => "features",
            Self::Tokens => "tokens",
            Self::Alignment => "alignment",
            Self::Embeddings => "embeddings",
            Self::Posteriors => "posteriors",
            Self::Other => "other",
        }
    }
}

/// The host side of a copy.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum HostMemory {
    /// Page-locked staging.
    Pinned,
    /// Ordinary pageable memory.
    Pageable,
    /// Issued inside a third-party crate (memory type not ours to choose).
    Upstream,
}

impl HostMemory {
    /// The label value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Pinned => "pinned",
            Self::Pageable => "pageable",
            Self::Upstream => "upstream",
        }
    }
}

/// Copy direction.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Direction {
    /// Host to device.
    H2d,
    /// Device to host.
    D2h,
}

impl Direction {
    /// The label value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::H2d => "h2d",
            Self::D2h => "d2h",
        }
    }
}

/// Counts copies engine-wide and per job. Cheap to clone.
#[derive(Debug, Clone)]
pub struct TransferMeter {
    metrics: Arc<EngineMetrics>,
}

impl TransferMeter {
    /// A meter writing into `metrics`.
    #[must_use]
    pub const fn new(metrics: Arc<EngineMetrics>) -> Self {
        Self { metrics }
    }

    /// Records one host-to-device copy of `bytes`.
    #[expect(
        clippy::too_many_arguments,
        reason = "the signature wave-1 plan §5.4 fixes for every transfer site"
    )]
    pub fn h2d(
        &self,
        job: Option<&JobMeter>,
        kind: TransferKind,
        bytes: u64,
        mem: HostMemory,
        stage: StageName,
    ) {
        self.metrics
            .h2d_bytes
            .get_or_create(&TransferLabels { kind })
            .inc_by(bytes);
        self.copy(Direction::H2d, stage, mem);
        if let Some(job) = job {
            job.add_transfer(Direction::H2d, bytes, mem);
        }
    }

    /// Records one device-to-host copy of `bytes`.
    #[expect(
        clippy::too_many_arguments,
        reason = "the signature wave-1 plan §5.4 fixes for every transfer site"
    )]
    pub fn d2h(
        &self,
        job: Option<&JobMeter>,
        kind: TransferKind,
        bytes: u64,
        mem: HostMemory,
        stage: StageName,
    ) {
        self.metrics
            .d2h_bytes
            .get_or_create(&TransferLabels { kind })
            .inc_by(bytes);
        self.copy(Direction::D2h, stage, mem);
        if let Some(job) = job {
            job.add_transfer(Direction::D2h, bytes, mem);
        }
    }

    fn copy(&self, direction: Direction, stage: StageName, memory: HostMemory) {
        self.metrics
            .pcie_copies
            .get_or_create(&CopyLabels {
                direction,
                stage,
                memory,
            })
            .inc();
    }
}

//! What a Whisper model reports while it runs: every copy it issues, by direction and kind
//! (the transfer budgets), and every execution of its lane.
//!
//! This crate depends on no engine crate, so it reports through [`ModelObserver`]; the
//! engine binds it per model to `ot-engine-core`'s metrics, the same families every model of the
//! engine reports to (Triton's per-model statistics; the engine's metrics table):
//!
//! | Report | Metric |
//! |---|---|
//! | [`ModelObserver::transfer`] | `ot_engine_h2d_bytes_total{kind}`, `ot_engine_d2h_bytes_total{kind}` (`TransferMeter`), kind by [`TransferKind::engine_label`] |
//! | [`ModelObserver::exec`] | `ot_engine_model_compute_seconds{model,op,phase="infer"}`, `ot_engine_model_batch_size{model,op}`, `ot_engine_model_exec_count_total{model,op}`, `ot_engine_model_inference_count_total{model,op}` |
//! | [`ModelObserver::check_phase`] | `ot_engine_whisper_check_seconds{model,phase}`, phase by [`CheckPhase::as_str`] |
//! | [`ModelObserver::tune_file`] | `ot_engine_tune_file_total{model,outcome}` |
//! | [`ModelObserver::group_steps`] | `ot_engine_whisper_lane_group_steps_total{model,kind}`, kind by [`StepKind::as_str`] |
//!
//! The bench reads a [`TransferCounts`].

use std::sync::atomic::{AtomicU64, Ordering};

use crate::tune::Origin;

/// Which way a copy went.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Direction {
    /// Host to device.
    H2d,
    /// Device to host.
    D2h,
}

/// The host memory a copy read from or wrote to (the `memory` label of
/// `ot_engine_pcie_copies_total`).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Memory {
    /// Page-locked: the driver DMAs it directly and the copy is queued on the stream.
    Pinned,
    /// Pageable: the driver stages it through a buffer of its own, and the host waits.
    Pageable,
}

/// What a copy carried.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TransferKind {
    /// Audio samples.
    Pcm,
    /// Log-mel features. Zero on the device-input path.
    Features,
    /// Prompts, token rows and the lane state a check reads.
    Tokens,
    /// Alignment matrices and token probabilities.
    Alignment,
    /// Model weights, once per load.
    Weights,
    /// Control tables: window lists, page tables, slot ids, search rules.
    Control,
}

impl TransferKind {
    /// Every kind.
    pub const ALL: [Self; 6] = [
        Self::Pcm,
        Self::Features,
        Self::Tokens,
        Self::Alignment,
        Self::Weights,
        Self::Control,
    ];

    /// The engine's `kind` label (`ot-engine-core`'s `TransferKind`), which has no separate
    /// weights or control kind.
    #[must_use]
    pub const fn engine_label(self) -> &'static str {
        match self {
            Self::Pcm => "pcm",
            Self::Features => "features",
            Self::Tokens => "tokens",
            Self::Alignment => "alignment",
            Self::Weights | Self::Control => "other",
        }
    }

    const fn index(self) -> usize {
        self as usize
    }
}

/// One kind of execution of a Whisper lane (the `op` label).
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ModelOp {
    /// An encoder pass over a batch of windows, its device front end included.
    Encode,
    /// One round of step graphs up to a check, over the windows decoding.
    Decode,
    /// The alignment passes of the windows a check decoded, their matrices post-processed and
    /// read back; `items` counts the windows.
    Align,
}

/// What a lane group spent a step on (the `kind` label of the group-step counter).
///
/// A group feeds its prompt one token per step, then decides one token per step, then, for a
/// window that asks for alignment, used to replay its best hypothesis one token per step. The
/// lane now aligns in one pass of rows outside the step graphs (plan W1), so it reports no
/// `Replay` group-step: the counter's `replay` series stays at zero, which is how a deployment
/// sees that the one-pass alignment is in.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum StepKind {
    /// Feeding the prompt but its last token.
    Prompt,
    /// Choosing tokens: the step that feeds the last prompt token and every later one.
    Search,
    /// Retired: the stepwise teacher-forced alignment, one token per step; zero since the
    /// one-pass alignment.
    Replay,
}

impl StepKind {
    /// Every kind.
    pub const ALL: [Self; 3] = [Self::Prompt, Self::Search, Self::Replay];

    /// The label value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Prompt => "prompt",
            Self::Search => "search",
            Self::Replay => "replay",
        }
    }
}

/// A part of the device thread's work around one check of the decode lane (the `phase` label
/// of the check histogram). Together they cover the thread's time between checks, so the share
/// that is not spent waiting for the device shows.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum CheckPhase {
    /// Queueing the step graphs and waiting for the device to run them.
    WaitGraph,
    /// Reading the lane state, finished groups and alignments back, and retiring groups.
    ReadState,
    /// Handing finished windows, in their jobs' order, to the delivery thread, which turns them
    /// into results (the device thread waits here only when that thread is a full backlog behind).
    Deliver,
    /// Taking windows in on the host: placing their audio (device PCM, or the PCM the host front
    /// end reads), the featurising aside.
    Admit,
    /// The lane encoding the windows taken in and writing their groups, before it steps.
    Encode,
    /// Log-mel features computed on the host.
    Featurise,
}

impl CheckPhase {
    /// Every phase.
    pub const ALL: [Self; 6] = [
        Self::WaitGraph,
        Self::ReadState,
        Self::Deliver,
        Self::Admit,
        Self::Encode,
        Self::Featurise,
    ];

    /// The label value.
    #[must_use]
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::WaitGraph => "wait_graph",
            Self::ReadState => "read_state",
            Self::Deliver => "deliver",
            Self::Admit => "admit",
            Self::Encode => "encode",
            Self::Featurise => "featurise",
        }
    }
}

/// Receives what a model reports.
pub trait ModelObserver: Send + Sync + std::fmt::Debug {
    /// One copy of `bytes` through `memory`.
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64, memory: Memory);

    /// One execution of `op` over `items` windows that took `seconds` of host wall time, its
    /// device work included where the lane waits for it (a check, a read back).
    fn exec(&self, op: ModelOp, items: usize, seconds: f64) {
        let _ = (op, items, seconds);
    }

    /// `steps` group-steps the lane's groups spent on `kind` since the last check, added at
    /// every check: a step a group took counts once whatever its width, and a step in which the
    /// group had already finished does not count.
    fn group_steps(&self, kind: StepKind, steps: u64) {
        let _ = (kind, steps);
    }

    /// `seconds` of host wall time the device thread spent in `phase`.
    fn check_phase(&self, phase: CheckPhase, seconds: f64) {
        let _ = (phase, seconds);
    }

    /// How the model's tune file was found when it loaded. A [`Origin::Stale`] file (another
    /// card, build or library version, or unreadable) is replaced, so the model's GEMM
    /// algorithms are chosen again and its output bits may differ from the last start's.
    fn tune_file(&self, origin: &Origin) {
        let _ = origin;
    }
}

/// Reports nothing.
#[derive(Debug, Clone, Copy, Default)]
pub struct NoObserver;

impl ModelObserver for NoObserver {
    fn transfer(&self, _direction: Direction, _kind: TransferKind, _bytes: u64, _memory: Memory) {}
}

/// Bytes copied so far, by direction and kind, and copies by host memory.
#[derive(Debug, Default)]
pub struct TransferCounts {
    bytes: [[AtomicU64; TransferKind::ALL.len()]; 2],
    copies: [[[AtomicU64; TransferKind::ALL.len()]; 2]; 2],
}

impl TransferCounts {
    /// Bytes copied `direction` of `kind` so far.
    #[must_use]
    pub fn bytes(&self, direction: Direction, kind: TransferKind) -> u64 {
        self.bytes[direction as usize][kind.index()].load(Ordering::Relaxed)
    }

    /// Copies `direction` of `kind` made through `memory`.
    #[must_use]
    pub fn copies(&self, direction: Direction, kind: TransferKind, memory: Memory) -> u64 {
        self.copies[memory as usize][direction as usize][kind.index()].load(Ordering::Relaxed)
    }

    /// Bytes copied `direction` of every kind but weights: what a run moves per audio.
    #[must_use]
    pub fn streamed(&self, direction: Direction) -> u64 {
        TransferKind::ALL
            .iter()
            .filter(|k| **k != TransferKind::Weights)
            .map(|k| self.bytes(direction, *k))
            .sum()
    }
}

impl ModelObserver for TransferCounts {
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64, memory: Memory) {
        self.bytes[direction as usize][kind.index()].fetch_add(bytes, Ordering::Relaxed);
        self.copies[memory as usize][direction as usize][kind.index()]
            .fetch_add(1, Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_add_up_by_direction_and_kind() {
        let counts = TransferCounts::default();
        counts.transfer(Direction::H2d, TransferKind::Pcm, 10, Memory::Pinned);
        counts.transfer(Direction::H2d, TransferKind::Pcm, 5, Memory::Pinned);
        counts.transfer(Direction::H2d, TransferKind::Weights, 100, Memory::Pageable);
        counts.transfer(Direction::D2h, TransferKind::Alignment, 7, Memory::Pinned);
        assert_eq!(counts.bytes(Direction::H2d, TransferKind::Pcm), 15);
        assert_eq!(counts.bytes(Direction::H2d, TransferKind::Features), 0);
        assert_eq!(counts.streamed(Direction::H2d), 15);
        assert_eq!(counts.streamed(Direction::D2h), 7);
        assert_eq!(TransferKind::Control.engine_label(), "other");
        let copies = |d, k, m| counts.copies(d, k, m);
        assert_eq!(copies(Direction::H2d, TransferKind::Pcm, Memory::Pinned), 2);
        assert_eq!(
            copies(Direction::H2d, TransferKind::Weights, Memory::Pageable),
            1
        );
        assert_eq!(
            copies(Direction::H2d, TransferKind::Weights, Memory::Pinned),
            0
        );
        assert_eq!(copies(Direction::D2h, TransferKind::Pcm, Memory::Pinned), 0);
    }
}

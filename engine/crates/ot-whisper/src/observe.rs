//! What a Whisper model reports while it runs: every copy it issues, by direction and kind
//! (WN plan section 5.10; the budgets of [MP §3.11.1]), and every execution of its lane.
//!
//! This crate depends on no engine crate (WN-10), so it reports through [`ModelObserver`]; the
//! engine binds it per model to `ot-engine-core`'s metrics, the same families every model of the
//! engine reports to (Triton's per-model statistics; the master plan's metrics table):
//!
//! | Report | Metric |
//! |---|---|
//! | [`ModelObserver::transfer`] | `ot_engine_h2d_bytes_total{kind}`, `ot_engine_d2h_bytes_total{kind}` (`TransferMeter`), kind by [`TransferKind::engine_label`] |
//! | [`ModelObserver::exec`] | `ot_engine_model_compute_seconds{model,op,phase="infer"}`, `ot_engine_model_batch_size{model,op}`, `ot_engine_model_exec_count_total{model,op}`, `ot_engine_model_inference_count_total{model,op}` |
//!
//! The bench reads a [`TransferCounts`].

use std::sync::atomic::{AtomicU64, Ordering};

/// Which way a copy went.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum Direction {
    /// Host to device.
    H2d,
    /// Device to host.
    D2h,
}

/// What a copy carried.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum TransferKind {
    /// Audio samples.
    Pcm,
    /// Log-mel features. Zero on the device-input path (D16).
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
    /// One round of step graphs up to a check, over the windows decoding or replaying.
    Decode,
    /// One window's alignment matrix, post-processed and read back.
    Align,
}

/// Receives what a model reports.
pub trait ModelObserver: Send + Sync + std::fmt::Debug {
    /// One copy of `bytes`.
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64);

    /// One execution of `op` over `items` windows that took `seconds` of host wall time, its
    /// device work included where the lane waits for it (a check, a read back).
    fn exec(&self, op: ModelOp, items: usize, seconds: f64) {
        let _ = (op, items, seconds);
    }
}

/// Reports nothing.
#[derive(Debug, Clone, Copy, Default)]
pub struct NoObserver;

impl ModelObserver for NoObserver {
    fn transfer(&self, _direction: Direction, _kind: TransferKind, _bytes: u64) {}
}

/// Bytes copied so far, by direction and kind.
#[derive(Debug, Default)]
pub struct TransferCounts {
    bytes: [[AtomicU64; TransferKind::ALL.len()]; 2],
}

impl TransferCounts {
    /// Bytes copied `direction` of `kind` so far.
    #[must_use]
    pub fn bytes(&self, direction: Direction, kind: TransferKind) -> u64 {
        self.bytes[direction as usize][kind.index()].load(Ordering::Relaxed)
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
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64) {
        self.bytes[direction as usize][kind.index()].fetch_add(bytes, Ordering::Relaxed);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn counts_add_up_by_direction_and_kind() {
        let counts = TransferCounts::default();
        counts.transfer(Direction::H2d, TransferKind::Pcm, 10);
        counts.transfer(Direction::H2d, TransferKind::Pcm, 5);
        counts.transfer(Direction::H2d, TransferKind::Weights, 100);
        counts.transfer(Direction::D2h, TransferKind::Alignment, 7);
        assert_eq!(counts.bytes(Direction::H2d, TransferKind::Pcm), 15);
        assert_eq!(counts.bytes(Direction::H2d, TransferKind::Features), 0);
        assert_eq!(counts.streamed(Direction::H2d), 15);
        assert_eq!(counts.streamed(Direction::D2h), 7);
        assert_eq!(TransferKind::Control.engine_label(), "other");
    }
}

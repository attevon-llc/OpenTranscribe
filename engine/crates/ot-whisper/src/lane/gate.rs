//! The scheduler gate, asked before every launch group (plan section 5.7; master plan section
//! 3.5, "Native `ot-whisper` checks the gate between decode step groups").
//!
//! A launch group is one step graph or one encoder layer segment (WN-12), so the longest piece
//! of work that can start while a live session waits is one of those, not a whole window batch
//! as with CTranslate2's `generate`. The engine adapter (LN-D) maps this trait onto L2-C's
//! `gate.checkpoint()`; this crate depends on no engine crate (WN-10).

use super::device::Launch;

/// Decides whether a launch group may start now.
pub trait Gate {
    /// Whether `launch`, expected to take `estimated_ms`, may start now. A refusal leaves the
    /// lane where it is; the next call resumes from there.
    fn may_launch(&mut self, launch: Launch, estimated_ms: f64) -> bool;
}

/// A gate that is always open (no live session, or the bench).
#[derive(Debug, Clone, Copy, Default)]
pub struct OpenGate;

impl Gate for OpenGate {
    fn may_launch(&mut self, _launch: Launch, _estimated_ms: f64) -> bool {
        true
    }
}

impl<F: FnMut(Launch, f64) -> bool> Gate for F {
    fn may_launch(&mut self, launch: Launch, estimated_ms: f64) -> bool {
        self(launch, estimated_ms)
    }
}

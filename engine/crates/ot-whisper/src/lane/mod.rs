//! The decode lane: `G` groups × `W` rows with refill between checks (plan sections 2.2
//! WN-3..WN-6, 5.0 and 5.7).
//!
//! A group decodes one window; its `W` adjacent rows are the window's beams or sampled rows. A
//! finished group takes the next window at the next check while the other groups keep decoding,
//! which is what CTranslate2's `generate` cannot do. The design follows scriptrs' `DecodeLane`
//! (`src/cuda/decoder.rs:895-1266` at `fdc42fd`): a host mirror read back at checks, admission
//! only at a check, steps launched as captured graphs over a power-of-two span of groups, and a
//! step bound that fails one window alone.
//!
//! - [`state`]: the device state every step and search kernel reads and writes (LN-C1, extended
//!   here).
//! - [`device`]: the seam the lane drives. The CUDA lane implements it once the decoder step
//!   (LN-B2) and search (LN-B4) kernels land; [`host`] implements it now on the CPU.
//! - [`admit`]: what a window needs to start in a group (its `ctl` record, the lane's rules).
//! - [`check`]: what a check reads back and how a finished group becomes a result.
//! - [`gate`]: the scheduler gate asked before every launch group.
//! - [`driver`]: [`WhisperLane`], which admits, launches and checks.
//! - [`history`]: token walks through the history table.
//! - `replay`: the alignment replay a decoded window takes (LN-C4).

pub mod admit;
pub mod check;
pub mod device;
pub mod driver;
pub mod gate;
pub mod history;
pub mod host;
mod replay;
pub mod state;

pub use admit::{AlignRequest, GroupCtl, LaneRules, LaneWindow};
pub use device::{
    GroupReadback, GroupStart, GroupWrite, LaneDevice, LaneMirror, Launch, ReplayStart,
};
pub use driver::{Advance, Done, LaneConfig, Rejected, WhisperLane};
pub use gate::{Gate, OpenGate};
pub use state::{LaneLayout, LaneShape};

use thiserror::Error;

use crate::reference::model::ModelError;
use crate::search::DecodeError;

/// A window the lane could not decode, or a device that failed.
#[derive(Debug, Error)]
pub enum LaneError {
    /// The model could not run the input.
    #[error(transparent)]
    Model(#[from] ModelError),
    /// The search options or the prompt are not accepted.
    #[error(transparent)]
    Decode(#[from] DecodeError),
    /// The window's search does not fit this lane.
    #[error("the window does not fit the lane: {0}")]
    Fit(String),
    /// The group had not finished when every step it may take had run.
    #[error("the window did not finish within its {0} steps")]
    StepBound(usize),
    /// The device failed; the lane's state is unknown.
    #[error("device: {0}")]
    Device(String),
}
#[cfg(test)]
mod tests;

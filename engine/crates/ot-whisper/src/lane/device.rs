//! The device seam of the decode lane: what [`super::WhisperLane`] asks of a device.
//!
//! Every method maps onto a fixed piece of device work, so the CUDA lane is a thin
//! implementation over the kernels and the host reference ([`super::host`]) runs the same lane
//! logic on the CPU:
//!
//! | Method | CUDA lane | Kernels |
//! |---|---|---|
//! | [`LaneDevice::prepare`] | capture one step graph per span (cudakit `Gpu::capture`) | — |
//! | [`LaneDevice::encode_segment`] | one encoder layer segment; the last packs K/V into the slots | `wenc_*`, `wattn_*` |
//! | [`LaneDevice::write_groups`] | one pinned upload per admitted group: its packed record, scattered on the device | — |
//! | [`LaneDevice::launch`] | replay the span's graph: `steps` × (step, then search) | `wdec_*`, `wsearch_*` |
//! | [`LaneDevice::wait`] | the stream synchronised | — |
//! | [`LaneDevice::read_state`] | one pinned download: `flags`, `pos`, `gstate` packed on the device | — |
//! | [`LaneDevice::read_group`] | one pinned download: a finished group's rows and `fin_*` packed on the device | — |
//! | [`LaneDevice::align`] | one pass of rows over the windows' sequences, then the matrices and the probabilities home | `wdec_*`, `wsearch_token_prob`, `walign_*` |
//! | [`LaneDevice::read_capture`] | one pinned download of a decoding row's captured heads | — |

use super::LaneError;
use super::state::{LaneShape, ctl, gstate};
use crate::align::{AlignMatrix, HeadAttention};
use crate::input::WindowSource;
use crate::reference::align::AlignItem;

/// A window starting in a group: everything admission writes ("admission").
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GroupStart {
    /// The group.
    pub group: usize,
    /// The K/V slot holding the window's encoder output (`xslot[group]`).
    pub slot: usize,
    /// Prompt token ids, written to the group's first row.
    pub prompt: Vec<u32>,
    /// Whether timestamp rules apply (the rows' `TIMESTAMPS` flag).
    pub timestamps: bool,
    /// Whether the first row captures the alignment heads while it decodes (its `CAPTURE`
    /// flag, [`super::LaneWindow::capture`]).
    pub capture: bool,
    /// The group's `ctl` record.
    pub ctl: [u32; ctl::WORDS],
}

/// A decoded window's alignment: its best hypothesis's teacher-forced sequence, run as one pass
/// of rows ([`LaneDevice::align`]) while the window's encoder output is still in `slot`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AlignWindow {
    /// The window's group; its rows are cleared and decode nothing until it leaves.
    pub group: usize,
    /// The K/V slot that still holds the window's encoder output.
    pub slot: usize,
    /// Start sequence, `<|notimestamps|>`, the text tokens, `<|endoftext|>`.
    pub sequence: Vec<u32>,
    /// How the capture is post-processed.
    pub item: AlignItem,
}

/// One write of admission.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum GroupWrite {
    /// Start a window: reset the group's rows and counters and write its prompt and `ctl`.
    Start(GroupStart),
    /// Stop a group: clear its rows' flags so no step touches them.
    Clear(usize),
}

/// A launch group, as the gate sees it.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Launch {
    /// Segment `segment` of `segments` of an encode of `windows` windows.
    Encode {
        /// Windows encoded together.
        windows: usize,
        /// This segment.
        segment: usize,
        /// Segments of the encode.
        segments: usize,
    },
    /// One step graph.
    Step {
        /// Groups stepped.
        span: usize,
        /// Steps in the graph.
        steps: usize,
    },
    /// The alignment passes of decoded windows.
    Align {
        /// Windows aligned.
        windows: usize,
        /// Their sequences' tokens, summed.
        tokens: usize,
    },
}

/// What a check reads of every row and group.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct LaneMirror {
    /// `flags`, `[R]`.
    pub flags: Vec<u32>,
    /// `pos`, `[R]`.
    pub pos: Vec<i32>,
    /// `gstate`, `[G]`.
    pub gstate: Vec<[u32; gstate::WORDS]>,
}

impl LaneMirror {
    /// A mirror of a fresh lane: every row cleared.
    #[must_use]
    pub(crate) fn new(shape: &LaneShape) -> Self {
        Self {
            flags: vec![0; shape.rows()],
            pos: vec![0; shape.rows()],
            gstate: vec![[0; gstate::WORDS]; shape.groups],
        }
    }
}

/// What a check reads of one finished group: its `W` rows and its finished candidates.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct GroupReadback {
    /// `tok` of the group's rows, `[W][T]`.
    pub tok: Vec<i32>,
    /// `hist` of the group's rows, `[W][T]`.
    pub hist: Vec<i32>,
    /// `score`, `[W]`.
    pub score: Vec<f32>,
    /// `len`, `[W]`.
    pub len: Vec<i32>,
    /// `nsp` of the first row.
    pub nsp: f32,
    /// `fin_score`, `[C + W - 1]`.
    pub fin_score: Vec<f32>,
    /// `fin_len`, `[C + W - 1]`.
    pub fin_len: Vec<i32>,
    /// `fin_hist`, `[C + W - 1][T]`.
    pub fin_hist: Vec<i32>,
}

/// The device a [`super::WhisperLane`] drives.
pub trait LaneDevice {
    /// The lane geometry.
    fn shape(&self) -> &LaneShape;

    /// Readies a step graph for each of `spans` of `steps` steps; nothing is captured later.
    ///
    /// # Errors
    ///
    /// [`LaneError::Device`] when a capture fails.
    fn prepare(&mut self, spans: &[usize], steps: usize) -> Result<(), LaneError>;

    /// Launch groups an encode of `windows` windows takes.
    fn encode_segments(&self, windows: usize) -> usize;

    /// Runs `segment` of the encode of `inputs`; once the last segment has run, slot
    /// `slots[i]` holds the cross K/V of window `i`.
    ///
    /// # Errors
    ///
    /// [`LaneError::Model`] for features of the wrong shape or an input the device cannot read,
    /// [`LaneError::Device`] on failure.
    fn encode_segment(
        &mut self,
        inputs: &[&WindowSource],
        slots: &[usize],
        segment: usize,
    ) -> Result<(), LaneError>;

    /// Applies admission's writes.
    ///
    /// # Errors
    ///
    /// [`LaneError::Device`] on failure.
    fn write_groups(&mut self, writes: &[GroupWrite]) -> Result<(), LaneError>;

    /// Runs `steps` steps over the first `span` groups (one graph replay).
    ///
    /// # Errors
    ///
    /// [`LaneError::Model`] or [`LaneError::Device`]; the lane's state is then unknown.
    fn launch(&mut self, span: usize, steps: usize) -> Result<(), LaneError>;

    /// Waits for every launch queued so far. [`Self::read_state`] waits too; a device that
    /// runs its launches as they are made has nothing to wait for.
    ///
    /// # Errors
    ///
    /// [`LaneError::Device`] when the device failed.
    fn wait(&mut self) -> Result<(), LaneError> {
        Ok(())
    }

    /// Reads every row's flags and position and every group's counters; waits for the device.
    ///
    /// # Errors
    ///
    /// [`LaneError::Device`] on failure.
    fn read_state(&mut self, mirror: &mut LaneMirror) -> Result<(), LaneError>;

    /// Reads a finished group.
    ///
    /// # Errors
    ///
    /// [`LaneError::Device`] on failure.
    fn read_group(&mut self, group: usize, out: &mut GroupReadback) -> Result<(), LaneError>;

    /// Aligns `windows`: each sequence runs as one pass of rows, row `p` feeding position `p`
    /// and attending to positions `0..=p`, with the alignment heads captured; returns each
    /// window's `[rows][frames]` matrix of its item and the probability of each text token, in
    /// order, bit for bit what the stepwise replay gives ([`crate::reference::replay`]).
    ///
    /// # Errors
    ///
    /// [`LaneError::Fit`] when the lane does not capture or a sequence does not fit,
    /// [`LaneError::Device`] on failure; the lane's state is then unknown.
    fn align(&mut self, windows: &[AlignWindow]) -> Result<Vec<AlignMatrix>, LaneError>;

    /// Reads what the first row of `group` captured while it decoded: the alignment heads at
    /// its first `positions` fed positions, over every frame of the lane.
    ///
    /// # Errors
    ///
    /// [`LaneError::Fit`] when the lane does not capture, [`LaneError::Device`] for a group
    /// that did not capture that many positions, or on failure.
    fn read_capture(
        &mut self,
        group: usize,
        positions: usize,
        out: &mut HeadAttention,
    ) -> Result<(), LaneError>;

    /// Expected milliseconds of a launch group: what the gate is asked with.
    fn estimate_ms(&self, launch: Launch) -> f64;
}

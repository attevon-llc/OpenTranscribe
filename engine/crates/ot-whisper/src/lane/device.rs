//! The device seam of the decode lane: what [`super::WhisperLane`] asks of a device.
//!
//! Every method maps onto a fixed piece of device work, so the CUDA lane is a thin
//! implementation over the kernels and the host reference ([`super::host`]) runs the same lane
//! logic on the CPU:
//!
//! | Method | CUDA lane | Kernels |
//! |---|---|---|
//! | [`LaneDevice::prepare`] | capture one step graph per span (cudakit `Gpu::capture`) | — |
//! | [`LaneDevice::encode_segment`] | one encoder layer segment (WN-12); the last packs K/V into the slots | `wenc_*`, `wattn_*` |
//! | [`LaneDevice::write_groups`] | one pinned upload of the admitted groups' rows | — |
//! | [`LaneDevice::launch`] | replay the span's graph: `steps` × (step, then search) | `wdec_*`, `wsearch_*` |
//! | [`LaneDevice::read_state`] | pinned download of `flags`, `pos`, `gstate` | — |
//! | [`LaneDevice::read_group`] | pinned download of a finished group's rows and `fin_*` | — |

use super::LaneError;
use super::state::{LaneShape, ctl, gstate};

/// A window starting in a group: everything admission writes (plan section 5.0, "admission").
#[derive(Debug, Clone, PartialEq)]
pub struct GroupStart {
    /// The group.
    pub group: usize,
    /// The K/V slot holding the window's encoder output (`xslot[group]`).
    pub slot: usize,
    /// Prompt token ids, written to the group's first row.
    pub prompt: Vec<u32>,
    /// Whether timestamp rules apply (the rows' `TIMESTAMPS` flag).
    pub timestamps: bool,
    /// The group's `ctl` record.
    pub ctl: [u32; ctl::WORDS],
}

/// One write of admission.
#[derive(Debug, Clone, PartialEq)]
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
}

/// What a check reads of every row and group.
#[derive(Debug, Clone, Default, PartialEq)]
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
    pub fn new(shape: &LaneShape) -> Self {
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

    /// Runs `segment` of the encode of `features`; once the last segment has run, slot
    /// `slots[i]` holds the cross K/V of window `i`.
    ///
    /// # Errors
    ///
    /// [`LaneError::Model`] for features of the wrong shape, [`LaneError::Device`] on failure.
    fn encode_segment(
        &mut self,
        features: &[&[f32]],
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

    /// Expected milliseconds of a launch group: what the gate is asked with.
    fn estimate_ms(&self, launch: Launch) -> f64;
}

//! The host reference of the lane device: every buffer of the lane state (plan section 5.0) as
//! host arrays, and a step that does what the step kernels (LN-B2) and the search kernels
//! (LN-B4) will do on them.
//!
//! It is the oracle the CUDA lane is compared with (determinism across `G` and refill orders,
//! plan section 3.2) and it lets every lane test run on a CPU. Arithmetic is the host model's
//! FP32; the search decisions are LN-C3's ([`crate::reference::search`]), applied to the
//! history table instead of token vectors.
//!
//! - [`stepper`]: one row's decoder step with history-indexed self-attention.
//! - [`search`]: one group's decision on the arrays.

pub mod search;
pub mod stepper;

pub use stepper::{EncodeMemo, ModelStepper, RowStepper};

use super::LaneError;
use super::admit::LaneRules;
use super::device::{GroupReadback, GroupStart, GroupWrite, LaneDevice, LaneMirror, Launch};
use super::state::{LaneShape, ctl, flag, gstate};

/// The lane state as host arrays, one field per buffer of plan section 5.0 (the K/V caches
/// live in the [`RowStepper`]).
#[derive(Debug, Clone)]
pub struct LaneArrays {
    /// Geometry.
    pub shape: LaneShape,
    /// `tok`, `[R][T]`.
    pub tok: Vec<i32>,
    /// `pos`, `[R]`.
    pub pos: Vec<i32>,
    /// `plen`, `[R]`.
    pub plen: Vec<i32>,
    /// `flags`, `[R]`.
    pub flags: Vec<u32>,
    /// `xslot`, `[G]`.
    pub xslot: Vec<i32>,
    /// `hist`, `[R][T]`.
    pub hist: Vec<i32>,
    /// `score`, `[R]`.
    pub score: Vec<f32>,
    /// `len`, `[R]`.
    pub len: Vec<i32>,
    /// `nsp`, `[R]`.
    pub nsp: Vec<f32>,
    /// `fin_score`, `[G][F]` with `F` = [`LaneShape::finished_slots`].
    pub fin_score: Vec<f32>,
    /// `fin_len`, `[G][F]`; -1 marks an empty slot.
    pub fin_len: Vec<i32>,
    /// `fin_hist`, `[G][F][T]`.
    pub fin_hist: Vec<i32>,
    /// `ctl`, `[G]`.
    pub ctl: Vec<[u32; ctl::WORDS]>,
    /// `gstate`, `[G]`.
    pub gstate: Vec<[u32; gstate::WORDS]>,
}

impl LaneArrays {
    pub(crate) fn new(shape: LaneShape) -> Self {
        let (r, g, t, f) = (
            shape.rows(),
            shape.groups,
            shape.positions,
            shape.finished_slots(),
        );
        Self {
            shape,
            tok: vec![-1; r * t],
            pos: vec![0; r],
            plen: vec![0; r],
            flags: vec![0; r],
            xslot: vec![0; g],
            hist: vec![-1; r * t],
            score: vec![0.0; r],
            len: vec![0; r],
            nsp: vec![0.0; r],
            fin_score: vec![0.0; g * f],
            fin_len: vec![-1; g * f],
            fin_hist: vec![-1; g * f * t],
            ctl: vec![[0; ctl::WORDS]; g],
            gstate: vec![[0; gstate::WORDS]; g],
        }
    }

    pub(crate) fn start(&mut self, s: &GroupStart) -> Result<(), LaneError> {
        let (w, t, f) = (
            self.shape.width,
            self.shape.positions,
            self.shape.finished_slots(),
        );
        let (g, row0) = (s.group, s.group * self.shape.width);
        let plen = i32::try_from(s.prompt.len()).map_err(|_| LaneError::Fit("prompt".into()))?;
        if g >= self.shape.groups || s.prompt.len() > t {
            return Err(LaneError::Device(format!(
                "group {g} or its prompt is outside the lane"
            )));
        }
        for r in row0..row0 + w {
            self.tok[r * t..(r + 1) * t].fill(-1);
            self.hist[r * t..(r + 1) * t].fill(-1);
            (self.pos[r], self.plen[r], self.flags[r]) = (0, plen, 0);
            (self.score[r], self.len[r], self.nsp[r]) = (0.0, 0, 0.0);
        }
        for (j, token) in s.prompt.iter().enumerate() {
            self.tok[row0 * t + j] = i32::try_from(*token).unwrap_or(-1);
        }
        self.flags[row0] = flag::ACTIVE | if s.timestamps { flag::TIMESTAMPS } else { 0 };
        self.xslot[g] = i32::try_from(s.slot).unwrap_or(-1);
        self.ctl[g] = s.ctl;
        self.gstate[g] = [0; gstate::WORDS];
        self.fin_len[g * f..(g + 1) * f].fill(-1);
        Ok(())
    }

    pub(crate) fn clear(&mut self, g: usize) {
        let w = self.shape.width;
        if g < self.shape.groups {
            self.flags[g * w..(g + 1) * w].fill(0);
            self.gstate[g] = [0; gstate::WORDS];
        }
    }
}

/// The host reference lane device over a [`RowStepper`].
#[derive(Debug)]
pub struct HostLane<S: RowStepper> {
    stepper: S,
    rules: LaneRules,
    arrays: LaneArrays,
    slots: Vec<Option<S::Window>>,
    prepared: (Vec<usize>, usize),
    launches: Vec<Launch>,
}

impl<S: RowStepper> HostLane<S> {
    /// A lane of `shape` stepping with `stepper` under `rules`; one K/V slot per group.
    #[must_use]
    pub fn new(stepper: S, shape: LaneShape, rules: LaneRules) -> Self {
        Self {
            stepper,
            rules,
            arrays: LaneArrays::new(shape),
            slots: (0..shape.groups).map(|_| None).collect(),
            prepared: (Vec::new(), 0),
            launches: Vec::new(),
        }
    }

    /// Every launch group run so far, in order.
    #[must_use]
    pub fn launches(&self) -> &[Launch] {
        &self.launches
    }

    /// The state arrays.
    #[must_use]
    pub fn arrays(&self) -> &LaneArrays {
        &self.arrays
    }

    fn step_once(&mut self, span: usize) -> Result<(), LaneError> {
        let a = &mut self.arrays;
        let (w, t) = (a.shape.width, a.shape.positions);
        let mut logits: Vec<Option<Vec<f32>>> = vec![None; span * w];
        for (r, out) in logits.iter_mut().enumerate() {
            if a.flags[r] & flag::ACTIVE == 0 || a.flags[r] & flag::DONE != 0 {
                continue;
            }
            let slot = usize::try_from(a.xslot[r / w]).unwrap_or(usize::MAX);
            let window = self
                .slots
                .get(slot)
                .and_then(Option::as_ref)
                .ok_or_else(|| LaneError::Device(format!("row {r} reads an empty slot")))?;
            let p = usize::try_from(a.pos[r]).unwrap_or(usize::MAX);
            if p >= t {
                return Err(LaneError::Device(format!("row {r} is past its positions")));
            }
            let token = u32::try_from(a.tok[r * t + p])
                .map_err(|_| LaneError::Device(format!("row {r} has no token at {p}")))?;
            a.hist[r * t + p] = i32::try_from(r).unwrap_or(-1);
            *out = Some(
                self.stepper
                    .step(window, r, token, &a.hist[r * t..=r * t + p])?,
            );
        }
        for g in 0..span {
            search::group_step(a, &self.rules, g, &logits)?;
        }
        Ok(())
    }
}

impl<S: RowStepper> LaneDevice for HostLane<S> {
    fn shape(&self) -> &LaneShape {
        &self.arrays.shape
    }

    fn prepare(&mut self, spans: &[usize], steps: usize) -> Result<(), LaneError> {
        self.prepared = (spans.to_vec(), steps);
        Ok(())
    }

    fn encode_segments(&self, _windows: usize) -> usize {
        1
    }

    fn encode_segment(
        &mut self,
        features: &[&[f32]],
        slots: &[usize],
        segment: usize,
    ) -> Result<(), LaneError> {
        self.launches.push(Launch::Encode {
            windows: features.len(),
            segment,
            segments: 1,
        });
        for (f, slot) in features.iter().zip(slots) {
            let window = self.stepper.encode(f)?;
            let target = self
                .slots
                .get_mut(*slot)
                .ok_or_else(|| LaneError::Device(format!("slot {slot} outside the lane")))?;
            *target = Some(window);
        }
        Ok(())
    }

    fn write_groups(&mut self, writes: &[GroupWrite]) -> Result<(), LaneError> {
        for write in writes {
            match write {
                GroupWrite::Start(s) => self.arrays.start(s)?,
                GroupWrite::Clear(g) => self.arrays.clear(*g),
            }
        }
        Ok(())
    }

    fn launch(&mut self, span: usize, steps: usize) -> Result<(), LaneError> {
        if !self.prepared.0.contains(&span) || self.prepared.1 != steps {
            return Err(LaneError::Device(format!(
                "no graph was prepared for span {span} of {steps} steps"
            )));
        }
        self.launches.push(Launch::Step { span, steps });
        for _ in 0..steps {
            self.step_once(span)?;
        }
        Ok(())
    }

    fn read_state(&mut self, mirror: &mut LaneMirror) -> Result<(), LaneError> {
        let a = &self.arrays;
        mirror.flags.clone_from(&a.flags);
        mirror.pos.clone_from(&a.pos);
        mirror.gstate.clone_from(&a.gstate);
        Ok(())
    }

    fn read_group(&mut self, group: usize, out: &mut GroupReadback) -> Result<(), LaneError> {
        let a = &self.arrays;
        let (w, t, f) = (a.shape.width, a.shape.positions, a.shape.finished_slots());
        let rows = group * w..(group + 1) * w;
        if group >= a.shape.groups {
            return Err(LaneError::Device(format!("group {group} outside the lane")));
        }
        out.tok = a.tok[rows.start * t..rows.end * t].to_vec();
        out.hist = a.hist[rows.start * t..rows.end * t].to_vec();
        out.score = a.score[rows.clone()].to_vec();
        out.len = a.len[rows.clone()].to_vec();
        out.nsp = a.nsp[rows.start];
        out.fin_score = a.fin_score[group * f..(group + 1) * f].to_vec();
        out.fin_len = a.fin_len[group * f..(group + 1) * f].to_vec();
        out.fin_hist = a.fin_hist[group * f * t..(group + 1) * f * t].to_vec();
        Ok(())
    }

    fn estimate_ms(&self, launch: Launch) -> f64 {
        // The host reference has no cost model; LN-H's measured table replaces this on the
        // device (plan section 5.12). One unit per row-step keeps the gate tests meaningful.
        match launch {
            Launch::Encode { windows, .. } => windows as f64,
            Launch::Step { span, steps } => (span * self.arrays.shape.width * steps) as f64,
        }
    }
}

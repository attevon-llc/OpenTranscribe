//! The host reference of the lane device: every buffer of the lane state as
//! host arrays, and a step that does what the step kernels and the search kernels
//! will do on them.
//!
//! It is the oracle the CUDA lane is compared with (determinism across `G` and refill orders)
//! and it lets every lane test run on a CPU. Arithmetic is the stepper's: the
//! host model's FP32 ([`ModelStepper`]) or the CPU backend's ([`crate::cpu::CpuStepper`]), which
//! serves CPU-only hosts on this same lane; the search decisions are the host reference's
//! ([`crate::reference::search`]), applied to the
//! history table instead of token vectors.
//!
//! - [`stepper`]: one row's decoder step with history-indexed self-attention.
//! - [`search`]: one group's decision on the arrays.

pub mod search;
pub mod stepper;

pub use stepper::{EncodeMemo, ModelStepper, RowOut, RowStep, RowStepper};

use super::LaneError;
use super::admit::LaneRules;
use super::device::{
    GroupReadback, GroupStart, GroupWrite, LaneDevice, LaneMirror, Launch, ReplayStart,
};
use super::state::{LaneShape, ctl, flag, gstate};
use crate::align::{AlignMatrix, HeadAttention};
use crate::input::WindowSource;
use crate::reference::align::{AlignItem, AlignPost, post, token_prob};

/// The lane state as host arrays, one field per buffer (the K/V caches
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
        self.flags[row0] = flag::ACTIVE
            | if s.timestamps { flag::TIMESTAMPS } else { 0 }
            | if s.capture { flag::CAPTURE } else { 0 };
        self.xslot[g] = i32::try_from(s.slot).unwrap_or(-1);
        self.ctl[g] = s.ctl;
        self.gstate[g] = [0; gstate::WORDS];
        self.fin_len[g * f..(g + 1) * f].fill(-1);
        Ok(())
    }

    /// Writes group `s.group`'s alignment replay: its first row feeds the sequence with
    /// `ACTIVE | FORCED | CAPTURE`, its other rows are cleared.
    pub(crate) fn replay(&mut self, s: &ReplayStart) -> Result<(), LaneError> {
        let (w, t) = (self.shape.width, self.shape.positions);
        let (g, row0) = (s.group, s.group * w);
        if g >= self.shape.groups || s.sequence.len() > t || row0 >= self.shape.replay_rows {
            return Err(LaneError::Device(format!(
                "group {g}, its replay row or its sequence is outside the lane"
            )));
        }
        let plen = i32::try_from(s.sequence.len()).map_err(|_| LaneError::Fit("replay".into()))?;
        for r in row0..row0 + w {
            self.tok[r * t..(r + 1) * t].fill(-1);
            self.hist[r * t..(r + 1) * t].fill(-1);
            (self.pos[r], self.plen[r], self.flags[r]) = (0, plen, 0);
            (self.score[r], self.len[r], self.nsp[r]) = (0.0, 0, 0.0);
        }
        for (j, token) in s.sequence.iter().enumerate() {
            self.tok[row0 * t + j] = i32::try_from(*token).unwrap_or(-1);
        }
        self.flags[row0] = flag::ACTIVE | flag::FORCED | flag::CAPTURE;
        self.xslot[g] = i32::try_from(s.slot).unwrap_or(-1);
        self.gstate[g] = [0; gstate::WORDS];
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

/// The alignment replay's buffers on the host: `align` and `tprob`.
#[derive(Debug, Default)]
struct HostCapture {
    /// `(layer, head)` of each captured head, in capture order.
    heads: Vec<[usize; 2]>,
    /// The model's post-processing of a replay's capture.
    post: AlignPost,
    /// Per replay row, `[tokens][heads][frames]`, written as the row feeds (a replay's
    /// sequence, or every position a capturing row can reach).
    align: Vec<Vec<f32>>,
    /// `[R][T]`: at fed position `p`, the probability of the token at `p + 1`.
    tprob: Vec<f32>,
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
    capture: HostCapture,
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
            capture: HostCapture {
                tprob: vec![0.0; shape.rows() * shape.positions],
                ..HostCapture::default()
            },
        }
    }

    /// Captures the cross-attention of `heads`, `(layer, head)` pairs, for alignment replays,
    /// and post-processes it as `post` says; the lane's [`LaneShape::capture_heads`] must count
    /// them.
    #[must_use]
    pub fn with_alignment_heads(mut self, heads: Vec<[usize; 2]>, post: AlignPost) -> Self {
        self.capture.heads = heads;
        self.capture.post = post;
        self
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

    /// A zeroed capture buffer of `positions` positions for the first row of `group`, which
    /// it returns.
    fn capture_buffer(&mut self, group: usize, positions: usize) -> Result<usize, LaneError> {
        if self.capture.heads.is_empty() {
            return Err(LaneError::Fit(
                "the lane captures no alignment heads".into(),
            ));
        }
        let shape = &self.arrays.shape;
        let row0 = group * shape.width;
        if self.capture.align.len() <= row0 {
            self.capture.align.resize_with(row0 + 1, Vec::new);
        }
        self.capture.align[row0] = vec![0.0; positions * self.capture.heads.len() * shape.frames];
        Ok(row0)
    }

    fn step_once(&mut self, span: usize) -> Result<(), LaneError> {
        let a = &mut self.arrays;
        let (w, t) = (a.shape.width, a.shape.positions);
        // Every active row's slot, token and position, its history entry written first.
        let mut active = Vec::new();
        for r in 0..span * w {
            if a.flags[r] & flag::ACTIVE == 0 || a.flags[r] & flag::DONE != 0 {
                continue;
            }
            let slot = usize::try_from(a.xslot[r / w]).unwrap_or(usize::MAX);
            let p = usize::try_from(a.pos[r]).unwrap_or(usize::MAX);
            if p >= t {
                return Err(LaneError::Device(format!("row {r} is past its positions")));
            }
            let token = u32::try_from(a.tok[r * t + p])
                .map_err(|_| LaneError::Device(format!("row {r} has no token at {p}")))?;
            a.hist[r * t + p] = i32::try_from(r).unwrap_or(-1);
            active.push((r, slot, token, p));
        }
        let steps = active
            .iter()
            .map(|&(r, slot, token, p)| {
                let window = self
                    .slots
                    .get(slot)
                    .and_then(Option::as_ref)
                    .ok_or_else(|| LaneError::Device(format!("row {r} reads an empty slot")))?;
                Ok(RowStep {
                    window,
                    row: r,
                    token,
                    hist: &a.hist[r * t..=r * t + p],
                    capture: a.flags[r] & flag::CAPTURE != 0,
                })
            })
            .collect::<Result<Vec<_>, LaneError>>()?;
        let outs = self.stepper.step_rows(&steps)?;
        let mut logits: Vec<Option<Vec<f32>>> = vec![None; span * w];
        for (&(r, _, _, p), out) in active.iter().zip(outs) {
            if let Some(cross) = &out.cross {
                capture_position(&mut self.capture, (r, p, a.shape.frames), cross)?;
            }
            logits[r] = Some(out.logits);
        }
        for (r, row_logits) in logits.iter().enumerate() {
            if a.flags[r] & flag::FORCED != 0
                && let Some(row_logits) = row_logits
            {
                forced_step(a, &mut self.capture.tprob, &self.rules, r, row_logits);
            }
        }
        for g in 0..span {
            search::group_step(a, &self.rules, g, &logits)?;
        }
        Ok(())
    }
}

/// Stores the captured heads of replay row `r` at fed position `p` from each layer's
/// cross-attention probabilities `[heads × frames]`: line `(p · capture heads + k)` of the row's
/// buffer, as `wdec_cross_pv` writes it.
fn capture_position(
    capture: &mut HostCapture,
    (r, p, frames): (usize, usize, usize),
    cross: &[Vec<f32>],
) -> Result<(), LaneError> {
    let k = capture.heads.len();
    let row = capture
        .align
        .get_mut(r)
        .filter(|row| row.len() >= (p + 1) * k * frames)
        .ok_or_else(|| LaneError::Device(format!("row {r} captures without a replay buffer")))?;
    for (slot, [layer, head]) in capture.heads.iter().enumerate() {
        let src = cross
            .get(*layer)
            .and_then(|probs| probs.get(head * frames..(head + 1) * frames))
            .ok_or_else(|| LaneError::Device(format!("no head {head} of layer {layer}")))?;
        let at = (p * k + slot) * frames;
        row[at..at + frames].copy_from_slice(src);
    }
    Ok(())
}

/// `wsearch_token_prob` for forced row `r` (`ot-whisper-kernels/src/wsearch/token_prob.rs`): the
/// probability of the next forced token at the fed position, then the next position; at the
/// sequence's last position the row is done instead.
fn forced_step(a: &mut LaneArrays, tprob: &mut [f32], rules: &LaneRules, r: usize, logits: &[f32]) {
    let t = a.shape.positions;
    let p = usize::try_from(a.pos[r]).unwrap_or(usize::MAX);
    let plen = usize::try_from(a.plen[r]).unwrap_or(0).min(t);
    if p + 1 >= plen {
        a.flags[r] |= flag::DONE;
        return;
    }
    let next = u32::try_from(a.tok[r * t + p + 1]).unwrap_or(u32::MAX);
    tprob[r * t + p] = token_prob(logits, next, rules.special.eot, rules.arithmetic);
    a.pos[r] += 1;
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
        inputs: &[&WindowSource],
        slots: &[usize],
        segment: usize,
    ) -> Result<(), LaneError> {
        self.launches.push(Launch::Encode {
            windows: inputs.len(),
            segment,
            segments: 1,
        });
        for (input, slot) in inputs.iter().zip(slots) {
            let window = match input {
                WindowSource::Features(f) => self.stepper.encode(f)?,
                WindowSource::Pcm(w) => {
                    let n_mels = self
                        .stepper
                        .mel_bins()
                        .ok_or_else(|| LaneError::Device("this stepper reads no audio".into()))?;
                    self.stepper.encode(&w.host_features(n_mels)?)?
                }
            };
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
                GroupWrite::Start(s) => {
                    self.arrays.start(s)?;
                    if s.capture {
                        let positions = self.arrays.shape.positions;
                        self.capture_buffer(s.group, positions)?;
                    }
                }
                GroupWrite::Replay(s) => {
                    self.arrays.replay(s)?;
                    let row0 = self.capture_buffer(s.group, s.sequence.len())?;
                    let t = self.arrays.shape.positions;
                    self.capture.tprob[row0 * t..(row0 + 1) * t].fill(0.0);
                }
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

    fn read_alignment(
        &mut self,
        group: usize,
        item: AlignItem,
        out: &mut AlignMatrix,
    ) -> Result<(), LaneError> {
        let shape = &self.arrays.shape;
        let (row0, t) = (group * shape.width, shape.positions);
        let heads = self.capture.heads.len();
        let probs = self
            .capture
            .align
            .get_mut(row0)
            .map(std::mem::take)
            .filter(|p| p.len() == item.tokens * heads * shape.frames)
            .ok_or_else(|| LaneError::Device(format!("group {group} has no finished replay")))?;
        out.values = post(
            &probs,
            (heads, shape.frames),
            item,
            self.capture.post,
            self.rules.arithmetic,
        )
        .map_err(|e| LaneError::Device(e.to_string()))?;
        out.rows = item.rows();
        out.frames = item.frames;
        let text = item.rows().saturating_sub(1);
        let first = row0 * t + item.first;
        out.text_token_probs = self.capture.tprob[first..first + text].to_vec();
        Ok(())
    }

    fn read_capture(
        &mut self,
        group: usize,
        positions: usize,
        out: &mut HeadAttention,
    ) -> Result<(), LaneError> {
        let shape = &self.arrays.shape;
        let row0 = group * shape.width;
        let (heads, frames) = (self.capture.heads.len(), shape.frames);
        let len = positions * heads * frames;
        let mut probs = self
            .capture
            .align
            .get_mut(row0)
            .map(std::mem::take)
            .filter(|p| positions > 0 && p.len() >= len)
            .ok_or_else(|| {
                LaneError::Device(format!("group {group} captured no {positions} positions"))
            })?;
        probs.truncate(len);
        *out = HeadAttention {
            positions,
            heads,
            frames,
            values: probs,
        };
        Ok(())
    }

    fn estimate_ms(&self, launch: Launch) -> f64 {
        // The host reference has no cost model; a measured table is to replace this on the
        // device. One unit per row-step keeps the gate tests meaningful.
        match launch {
            Launch::Encode { windows, .. } => windows as f64,
            Launch::Step { span, steps } => (span * self.arrays.shape.width * steps) as f64,
        }
    }
}

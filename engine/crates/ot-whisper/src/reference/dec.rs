//! Host reference of the decoder step kernels (`wdec_*`), at the kernels' FP16 rounding points.
//!
//! The arithmetic is [`super::ops`]' (checked against `transformers` in `tests/host_model.rs`);
//! this file adds what the device does on top: the lane device state (rows
//! at their own positions, the `[layers][lane_rows][positions][d]` cache, the K/V slots of
//! [`crate::xkv`]), live-row skipping, and FP16 storage rounded to nearest even where the kernel
//! stores, switchable off with [`Rounding::Fp32`] so a step can be compared with
//! `transformers` FP32. Values are FP32 holding FP16 values when rounding is on. A row is live
//! when [`live`] says so; outputs of other rows are left as they were, as on the device.
//! [`super::dec_step`] composes these into a whole decoder step.

use super::enc::round_f16;
use super::ops::{dot, softmax_inplace};
use crate::lane::state::flag;
use crate::xkv::{Half, XkvLayout};

/// Head width of every Whisper model, the kernels' `HEAD_DIM`.
pub const HEAD_DIM: usize = 64;

/// Whether values are rounded to FP16 where the kernels store them.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Rounding {
    /// The kernels' arithmetic: FP16 storage, rounded to nearest even.
    Fp16,
    /// No rounding: the FP32 oracle mode, comparable with `transformers` FP32.
    Fp32,
}

impl Rounding {
    /// `x` as the kernels store it.
    #[must_use]
    pub(crate) fn apply(self, x: f32) -> f32 {
        match self {
            Self::Fp16 => round_f16(x),
            Self::Fp32 => x,
        }
    }
}

/// The rows a step runs over and the lane they live in.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct StepShape {
    /// Rows stepped, from row 0: the span's groups times `width`.
    pub rows: usize,
    /// Rows per group `W`; a row's group is `row / width`.
    pub width: usize,
    /// Rows of the lane `R` (the cache's second dimension).
    pub lane_rows: usize,
    /// Positions per row `T`.
    pub positions: usize,
    /// Model width, a multiple of 64.
    pub d: usize,
    /// Decoder layers (the cache's first dimension).
    pub layers: usize,
}

impl StepShape {
    /// Heads of 64.
    #[must_use]
    pub fn heads(&self) -> usize {
        self.d / HEAD_DIM
    }

    /// Element offset of row `row`'s slot at position `pos` of layer `layer` in `kc`/`vc`.
    #[must_use]
    pub fn cache_slot(&self, layer: usize, row: usize, pos: usize) -> usize {
        ((layer * self.lane_rows + row) * self.positions + pos) * self.d
    }
}

/// The per-row state every step kernel reads: `tok` `[lane_rows][positions]`, `pos` and `flags`
/// `[lane_rows]`.
#[derive(Debug, Clone, Copy)]
pub struct RowState<'a> {
    /// Tokens.
    pub tok: &'a [i32],
    /// Positions.
    pub pos: &'a [i32],
    /// Flags (`crate::lane::state::flag`).
    pub flags: &'a [u32],
}

/// The position of `row` if it is live: `ACTIVE`, not `DONE`, `0 <= pos < positions`.
#[must_use]
pub fn live(rows: &RowState<'_>, shape: &StepShape, row: usize) -> Option<usize> {
    let f = *rows.flags.get(row)?;
    let p = usize::try_from(*rows.pos.get(row)?).ok()?;
    (f & flag::ACTIVE != 0 && f & flag::DONE == 0 && p < shape.positions).then_some(p)
}

/// One kernel call's context: the row state, the shape, the rounding and the decoder layer
/// (ignored by `embed`).
#[derive(Debug, Clone, Copy)]
pub struct StepCall<'a> {
    /// The row state.
    pub rows: RowState<'a>,
    /// The geometry.
    pub shape: StepShape,
    /// Where values are rounded.
    pub rounding: Rounding,
    /// The decoder layer.
    pub layer: usize,
}

/// `wdec_embed`: `x[r] = round(emb[tok[r][p]] + pos_emb[p])` for live rows, zero for the others;
/// a token outside `emb` (`[vocab][d]`) gives NaNs. `x` is `[rows][d]`.
pub(crate) fn embed(call: &StepCall<'_>, emb: &[f32], pos_emb: &[f32], x: &mut [f32]) {
    let StepCall {
        rows,
        shape,
        rounding,
        ..
    } = call;
    let shape = *shape;
    let d = shape.d;
    for (r, out) in x.chunks_exact_mut(d).take(shape.rows).enumerate() {
        let Some(p) = live(rows, &shape, r) else {
            out.fill(0.0);
            continue;
        };
        let token = usize::try_from(rows.tok[r * shape.positions + p]).ok();
        match token.and_then(|t| emb.get(t * d..(t + 1) * d)) {
            Some(e) => {
                let mut sum = e.to_vec();
                super::ops::add_inplace(&mut sum, &pos_emb[p * d..(p + 1) * d]);
                for (o, v) in out.iter_mut().zip(sum) {
                    *o = rounding.apply(v);
                }
            }
            None => out.fill(f32::NAN),
        }
    }
}

/// The self-attention cache: `kc`, `vc` `[layers][lane_rows][positions][d]`.
#[derive(Debug)]
pub struct Cache<'a> {
    /// Keys.
    pub kc: &'a mut [f32],
    /// Values.
    pub vc: &'a mut [f32],
    /// The history table `hist`, `[lane_rows][positions]`.
    pub hist: &'a mut [i32],
}

/// The self-attention cache and history table, for reading.
#[derive(Debug, Clone, Copy)]
pub struct CacheRef<'a> {
    /// Keys, `[layers][lane_rows][positions][d]`.
    pub kc: &'a [f32],
    /// Values, as `kc`.
    pub vc: &'a [f32],
    /// `hist[r][j]`: the row whose slot holds position `j` of row `r`'s hypothesis.
    pub hist: &'a [i32],
}

/// `wdec_kv_write`: the K and V columns of `qkv[r]` (`[rows][3d]`) into slot `(layer, r, p)` of
/// the cache, for live rows, and `hist[r][p] = r`: the row holds its own newest position.
pub fn kv_write(call: &StepCall<'_>, qkv: &[f32], cache: &mut Cache<'_>) {
    let (shape, layer) = (&call.shape, call.layer);
    let d = shape.d;
    for r in 0..shape.rows {
        let Some(p) = live(&call.rows, shape, r) else {
            continue;
        };
        let at = shape.cache_slot(layer, r, p);
        let src = &qkv[r * 3 * d..(r + 1) * 3 * d];
        cache.kc[at..at + d].copy_from_slice(&src[d..2 * d]);
        cache.vc[at..at + d].copy_from_slice(&src[2 * d..]);
        cache.hist[r * shape.positions + p] = r as i32;
    }
}

/// One head's single-query attention at the kernels' rounding points:
/// `round(Σ p_j v_j)` with `p = round(softmax(round(round(q / 8) · k_j)))`, sums in `f64`
/// ([`dot`], [`softmax_inplace`]). `keys` and `values` yield the head's 64 columns per position.
/// With `probs` it also returns the probabilities.
fn attend<'k>(
    q: &[f32],
    keys: impl Iterator<Item = &'k [f32]>,
    values: impl Iterator<Item = &'k [f32]>,
    rounding: Rounding,
    probs: Option<&mut Vec<f32>>,
) -> Vec<f32> {
    let q: Vec<f32> = q.iter().map(|v| rounding.apply(v * 0.125)).collect();
    let mut scores: Vec<f32> = keys.map(|k| rounding.apply(dot(&q, k) as f32)).collect();
    softmax_inplace(&mut scores);
    for p in &mut scores {
        *p = rounding.apply(*p);
    }
    let mut acc = vec![0.0f64; q.len()];
    for (p, v) in scores.iter().zip(values) {
        for (a, x) in acc.iter_mut().zip(v) {
            *a += f64::from(*p) * f64::from(*x);
        }
    }
    if let Some(out) = probs {
        out.clone_from(&scores);
    }
    acc.into_iter().map(|a| rounding.apply(a as f32)).collect()
}

/// `wdec_self_attn`: each live row's causal attention over its positions `0..=p`, position `j`
/// read from the slot of row `hist[r][j]`, into `out` `[rows][d]`; a history entry outside
/// the lane gives NaNs.
pub fn self_attn(call: &StepCall<'_>, qkv: &[f32], cache: &CacheRef<'_>, out: &mut [f32]) {
    let (shape, layer, rounding) = (&call.shape, call.layer, call.rounding);
    let d = shape.d;
    for r in 0..shape.rows {
        let Some(p) = live(&call.rows, shape, r) else {
            continue;
        };
        // The row holding each position of this hypothesis, or `None` outside the lane.
        let holders: Vec<Option<usize>> = (0..=p)
            .map(|j| {
                usize::try_from(cache.hist[r * shape.positions + j])
                    .ok()
                    .filter(|src| *src < shape.lane_rows)
            })
            .collect();
        for head in 0..shape.heads() {
            let cols = head * HEAD_DIM..(head + 1) * HEAD_DIM;
            if holders.iter().any(Option::is_none) {
                out[r * d..][cols].fill(f32::NAN);
                continue;
            }
            let slot = |j: usize| {
                let src = holders[j].unwrap_or(r);
                shape.cache_slot(layer, src, j) + cols.start
            };
            let q = &qkv[r * 3 * d..][cols.clone()];
            let keys = (0..=p).map(|j| &cache.kc[slot(j)..slot(j) + HEAD_DIM]);
            let values = (0..=p).map(|j| &cache.vc[slot(j)..slot(j) + HEAD_DIM]);
            let o = attend(q, keys, values, rounding, None);
            out[r * d..][cols].copy_from_slice(&o);
        }
    }
}

/// The windows' cross K/V: `xkv` in [`XkvLayout`] and each group's slot `xslot[g]`.
#[derive(Debug, Clone, Copy)]
pub struct Cross<'a> {
    /// The slots.
    pub xkv: &'a [f32],
    /// Their geometry.
    pub layout: XkvLayout,
    /// Slot of each group.
    pub xslot: &'a [i32],
}

/// Where `wdec_cross_pv` writes the alignment heads' probabilities of rows with `CAPTURE`:
/// row `r` that `stride` divides, with `a = r / stride < rows`, at position `p`, capture head
/// `aslot[layer · heads + head] = k >= 0`, to line `(a · positions + p) · heads + k` of `align`,
/// lines of `pitch` values.
#[derive(Debug)]
pub struct Capture<'a> {
    /// Capture head of each `(layer, head)`, or -1.
    pub aslot: &'a [i32],
    /// Capture rows the buffer holds.
    pub rows: usize,
    /// Lane rows per capture row: row `r` captures to row `r / stride` when `stride` divides it.
    pub stride: usize,
    /// Capture heads per position.
    pub heads: usize,
    /// Values per line (frames, padded).
    pub pitch: usize,
    /// The buffer.
    pub align: &'a mut [f32],
}

/// `wdec_cross_scores` + `wdec_cross_pv` + `wdec_cross_combine`: each live row's attention over
/// its window's frames, `out` `[rows][d]`; with `capture`, the probabilities of its alignment
/// heads. A slot outside the lane gives NaNs.
pub fn cross_attn(
    call: &StepCall<'_>,
    q: &[f32],
    cross: &Cross<'_>,
    mut capture: Option<&mut Capture<'_>>,
    out: &mut [f32],
) {
    let (shape, layer, rounding, rows) = (&call.shape, call.layer, call.rounding, &call.rows);
    let (d, layout) = (shape.d, &cross.layout);
    for r in 0..shape.rows {
        let Some(p) = live(rows, shape, r) else {
            continue;
        };
        let slot = cross
            .xslot
            .get(r / shape.width)
            .and_then(|s| usize::try_from(*s).ok())
            .filter(|s| *s < layout.slots);
        for head in 0..shape.heads() {
            let cols = head * HEAD_DIM..(head + 1) * HEAD_DIM;
            let Some(slot) = slot else {
                out[r * d..][cols].fill(f32::NAN);
                continue;
            };
            let block = |half| layout.head_block(slot, layer, half, head);
            let frames = |half| {
                cross.xkv[block(half)..block(half) + layout.frames * HEAD_DIM]
                    .chunks_exact(HEAD_DIM)
            };
            let mut probs = Vec::new();
            let o = attend(
                &q[r * d..][cols.clone()],
                frames(Half::K),
                frames(Half::V),
                rounding,
                Some(&mut probs),
            );
            out[r * d..][cols].copy_from_slice(&o);
            if let Some(c) = capture.as_deref_mut()
                && rows.flags[r] & flag::CAPTURE != 0
            {
                c.write(
                    (r, p),
                    layer * shape.heads() + head,
                    shape.positions,
                    &probs,
                );
            }
        }
    }
}

impl Capture<'_> {
    /// Writes `probs` of `(layer, head)` `index` for row `row` at position `p`, if the row has
    /// a capture row and the head is captured.
    fn write(&mut self, (row, p): (usize, usize), index: usize, positions: usize, probs: &[f32]) {
        let Some(k) = self
            .aslot
            .get(index)
            .and_then(|k| usize::try_from(*k).ok())
            .filter(|k| *k < self.heads)
        else {
            return;
        };
        let Some(line) = row
            .checked_rem(self.stride)
            .filter(|rem| *rem == 0)
            .map(|_| row / self.stride)
            .filter(|a| *a < self.rows)
        else {
            return;
        };
        let at = ((line * positions + p) * self.heads + k) * self.pitch;
        if let Some(dst) = self.align.get_mut(at..at + probs.len()) {
            dst.copy_from_slice(probs);
        }
    }
}

/// `wdec_gemv_*`: `y[r][o] = round(x[r] · w[o] + bias[o])` for `x` `[rows][inputs]` and `w`
/// `[outputs][inputs]`, the bias added before the one rounding, as `torch.addmm` does:
/// [`super::ops::linear`] rounded to FP16.
#[must_use]
pub fn gemv(x: &[f32], inputs: usize, w: &[f32], bias: Option<&[f32]>) -> Vec<f32> {
    super::ops::linear(x, inputs, w, bias)
        .into_iter()
        .map(round_f16)
        .collect()
}

/// `wdec_advance`: `pos[r] += 1` for every live row `r < pos.len()`, and the step counter.
pub fn advance(flags: &[u32], pos: &mut [i32], positions: usize, step: &mut u32) {
    *step += 1;
    for (p, f) in pos.iter_mut().zip(flags) {
        if f & flag::ACTIVE != 0
            && f & flag::DONE == 0
            && usize::try_from(*p).is_ok_and(|p| p < positions)
        {
            *p += 1;
        }
    }
}

#[cfg(test)]
#[path = "dec_tests.rs"]
mod tests;

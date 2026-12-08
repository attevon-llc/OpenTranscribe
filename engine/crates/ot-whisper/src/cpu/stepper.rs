//! The decoder step on the CPU: a [`RowStepper`] for the host decode lane whose rows of a step
//! share each weight read (one product per projection for every active row), with the K/V
//! cache of [`ModelStepper`](crate::lane::host::ModelStepper)'s layout and self-attention read
//! through the history table.
//!
//! The graph is [`HostModel::step`](crate::reference::model::HostModel::step)'s, its projections
//! on the weights packed at load (`super::packed`). Each row's
//! result is the one it would get alone: the products are row-invariant (`ot_cpu::gemm`) and
//! attention runs per row (self) or per window (cross), never across windows.

use std::ops::Range;
use std::sync::Arc;

use ot_cpu::CpuError;

use super::CpuModel;
use super::attention::{Attention, Operand};
use super::ops::layer_norm;
use super::packed::Layer;
use crate::lane::LaneError;
use crate::lane::host::{RowOut, RowStep, RowStepper};
use crate::reference::model::{Block, CrossKv, ModelError};
use crate::reference::ops::add_inplace;

/// One step's rows.
type Rows<'a> = [RowStep<'a, Arc<CrossKv>>];

fn model_error(e: CpuError) -> LaneError {
    LaneError::Model(e.into())
}

/// The CPU model as a [`RowStepper`]: a K/V cache of `rows × positions` slots per layer.
#[derive(Debug)]
pub struct CpuStepper<'m> {
    model: &'m CpuModel,
    rows: usize,
    positions: usize,
    k: Vec<f32>,
    v: Vec<f32>,
}

impl<'m> CpuStepper<'m> {
    /// A stepper for a lane of `rows` rows of `positions` positions.
    #[must_use]
    pub fn new(model: &'m CpuModel, rows: usize, positions: usize) -> Self {
        let dims = model.dims();
        let len = dims.decoder_layers * rows * positions * dims.d_model;
        Self {
            model,
            rows,
            positions,
            k: vec![0.0; len],
            v: vec![0.0; len],
        }
    }

    fn at(&self, layer: usize, row: usize, pos: usize) -> Range<usize> {
        let d = self.model.dims().d_model;
        let start = ((layer * self.rows + row) * self.positions + pos) * d;
        start..start + d
    }

    /// Checks every row's slot and history, as the reference stepper does.
    fn check(&self, rows: &Rows<'_>) -> Result<(), LaneError> {
        let vocab = self.model.dims().vocab_size;
        for r in rows {
            let pos = r.hist.len().saturating_sub(1);
            if r.row >= self.rows || pos >= self.positions || r.hist.is_empty() {
                return Err(LaneError::Device(format!(
                    "slot ({}, {pos}) outside the lane",
                    r.row
                )));
            }
            if r.token as usize >= vocab {
                return Err(ModelError::Token(r.token).into());
            }
            if let Some((j, src)) = r.hist[..pos]
                .iter()
                .enumerate()
                .find(|(_, s)| usize::try_from(**s).ok().is_none_or(|s| s >= self.rows))
            {
                return Err(LaneError::Device(format!("history entry {src} at {j}")));
            }
        }
        Ok(())
    }

    /// Every row's token embedding plus its position, `[rows][d]`.
    fn embed(&self, rows: &Rows<'_>) -> Vec<f32> {
        let m = &self.model.model;
        let d = m.dims.d_model;
        let mut x = Vec::with_capacity(rows.len() * d);
        for r in rows {
            let (t, pos) = (r.token as usize, r.hist.len() - 1);
            let start = x.len();
            x.extend_from_slice(&m.embed[t * d..(t + 1) * d]);
            add_inplace(&mut x[start..], &m.dec_pos[pos * d..(pos + 1) * d]);
        }
        x
    }

    fn step_here(&mut self, rows: &Rows<'_>) -> Result<Vec<RowOut>, LaneError> {
        self.check(rows)?;
        let cpu = self.model;
        let m = &cpu.model;
        let d = m.dims.d_model;
        let mut x = self.embed(rows);
        let mut cross: Vec<Vec<Vec<f32>>> = vec![Vec::new(); rows.len()];
        for (l, (block, layer)) in m.dec_blocks.iter().zip(&cpu.decoder.layers).enumerate() {
            self.self_attention(l, (block, layer), rows, &mut x)?;
            let probs = self.cross_attention(l, (block, layer), rows, &mut x)?;
            for (row, p) in cross.iter_mut().zip(probs) {
                row.extend(p);
            }
            cpu.mlp_through(
                &block.mlp_ln,
                &mut x,
                |h| layer.fc1.apply(&cpu.compute, h),
                |f| layer.fc2.apply(&cpu.compute, f),
            )
            .map_err(model_error)?;
        }
        let dec_out = layer_norm(&cpu.compute, &x, d, &m.dec_ln).map_err(model_error)?;
        let logits = cpu
            .compute
            .linear_packed(&dec_out, &cpu.decoder.logits, None)
            .map_err(model_error)?;
        let vocab = m.dims.vocab_size;
        Ok(rows
            .iter()
            .zip(logits.chunks_exact(vocab))
            .zip(cross)
            .map(|((r, logits), cross)| RowOut {
                logits: logits.to_vec(),
                cross: r.capture.then_some(cross),
            })
            .collect())
    }

    /// `x += out(attend(q, K, V))` with each row's keys and values gathered through its history.
    fn self_attention(
        &mut self,
        l: usize,
        (block, layer): (&Block, &Layer),
        rows: &Rows<'_>,
        x: &mut [f32],
    ) -> Result<(), LaneError> {
        let (d, heads) = (
            self.model.dims().d_model,
            self.model.dims().decoder_attention_heads,
        );
        let cpu = self.model;
        let h = layer_norm(&cpu.compute, x, d, &block.attn_ln).map_err(model_error)?;
        let qkv = layer.qkv.apply(&cpu.compute, &h).map_err(model_error)?;
        for (i, r) in rows.iter().enumerate() {
            let at = self.at(l, r.row, r.hist.len() - 1);
            let fused = &qkv[i * 3 * d..(i + 1) * 3 * d];
            self.k[at.clone()].copy_from_slice(&fused[d..2 * d]);
            self.v[at].copy_from_slice(&fused[2 * d..]);
        }
        let this = &*self;
        let attended = cpu
            .compute
            .collect(rows.len(), |i| {
                let r = &rows[i];
                // Positions before this one from the rows the history names (checked), this
                // one from the row itself, as the reference stepper reads them.
                let pos = r.hist.len() - 1;
                let (mut k, mut v) = (Vec::new(), Vec::new());
                let sources = r.hist[..pos]
                    .iter()
                    .map(|s| usize::try_from(*s).unwrap_or_default());
                for (j, src) in sources.chain([r.row]).enumerate() {
                    let at = this.at(l, src, j);
                    k.extend_from_slice(&this.k[at.clone()]);
                    v.extend_from_slice(&this.v[at]);
                }
                let keys = r.hist.len();
                Attention {
                    q: Operand::new(qkv.get(i * 3 * d..).unwrap_or_default(), 1, d),
                    k: Operand::new(&k, keys, d),
                    v: Operand::new(&v, keys, d),
                    d,
                    heads,
                }
                .run(false, None)
                .map(|a| a.out)
            })
            .map_err(model_error)?
            .concat();
        let out = layer
            .out
            .apply(&cpu.compute, &attended)
            .map_err(model_error)?;
        add_inplace(x, &out);
        Ok(())
    }

    /// `x += xout(attend(xq, window K, window V))`, the rows of one window in one call; returns
    /// each row's probabilities `[heads × frames]` for this layer when it is captured, else
    /// nothing.
    fn cross_attention(
        &self,
        l: usize,
        (block, layer): (&Block, &Layer),
        rows: &Rows<'_>,
        x: &mut [f32],
    ) -> Result<Vec<Option<Vec<f32>>>, LaneError> {
        let dims = self.model.dims();
        let (d, heads, frames) = (
            dims.d_model,
            dims.decoder_attention_heads,
            dims.max_source_positions,
        );
        let cpu = self.model;
        let h = layer_norm(&cpu.compute, x, d, &block.xattn_ln).map_err(model_error)?;
        let xq = layer.xq.apply(&cpu.compute, &h).map_err(model_error)?;
        let windows = by_window(rows);
        let per_window =
            cpu.compute
                .collect(
                    windows.len(),
                    |w| -> Result<(Vec<f32>, Vec<f32>), CpuError> {
                        let members = &windows[w];
                        let (k, v) = rows[members[0]].window.layer(l).ok_or_else(|| {
                            CpuError::Shape(format!("no cross K/V for layer {l}"))
                        })?;
                        let q: Vec<f32> = members
                            .iter()
                            .flat_map(|i| xq[i * d..(i + 1) * d].iter().copied())
                            .collect();
                        let capture = members.iter().any(|i| rows[*i].capture);
                        let a = Attention {
                            q: Operand::new(&q, members.len(), d),
                            k: Operand::new(k, frames, d),
                            v: Operand::new(v, frames, d),
                            d,
                            heads,
                        }
                        .run(capture, None)?;
                        Ok((a.out, a.probs))
                    },
                )
                .map_err(model_error)?;
        let mut attended = vec![0.0f32; rows.len() * d];
        let mut probs = vec![None; rows.len()];
        for (members, (out, p)) in windows.iter().zip(per_window) {
            let q_rows = members.len();
            for (n, i) in members.iter().enumerate() {
                attended[i * d..(i + 1) * d].copy_from_slice(&out[n * d..(n + 1) * d]);
                if rows[*i].capture {
                    // `p` is `[heads][q_rows][frames]`; the row's own lines, head by head.
                    probs[*i] = Some(
                        (0..heads)
                            .flat_map(|h| {
                                let at = (h * q_rows + n) * frames;
                                p[at..at + frames].iter().copied()
                            })
                            .collect(),
                    );
                }
            }
        }
        let out = layer
            .xout
            .apply(&cpu.compute, &attended)
            .map_err(model_error)?;
        add_inplace(x, &out);
        Ok(probs)
    }
}

/// Indices of `rows` grouped by the window they read, in first-seen order.
fn by_window(rows: &Rows<'_>) -> Vec<Vec<usize>> {
    let mut groups: Vec<Vec<usize>> = Vec::new();
    for (i, r) in rows.iter().enumerate() {
        match groups
            .iter_mut()
            .find(|g| Arc::ptr_eq(rows[g[0]].window, r.window))
        {
            Some(g) => g.push(i),
            None => groups.push(vec![i]),
        }
    }
    groups
}

impl RowStepper for CpuStepper<'_> {
    type Window = Arc<CrossKv>;

    fn mel_bins(&self) -> Option<usize> {
        Some(self.model.dims().num_mel_bins)
    }

    fn encode(&mut self, features: &[f32]) -> Result<Self::Window, LaneError> {
        let enc_out = self.model.encode(features)?;
        Ok(Arc::new(self.model.cross_kv(&enc_out)?))
    }

    fn step(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<Vec<f32>, LaneError> {
        let step = RowStep {
            window,
            row,
            token,
            hist,
            capture: false,
        };
        let out = self.step_rows(std::slice::from_ref(&step))?;
        out.into_iter()
            .next()
            .map(|o| o.logits)
            .ok_or_else(|| LaneError::Device("no step output".into()))
    }

    fn step_capture(
        &mut self,
        window: &Self::Window,
        row: usize,
        token: u32,
        hist: &[i32],
    ) -> Result<(Vec<f32>, Vec<Vec<f32>>), LaneError> {
        let step = RowStep {
            window,
            row,
            token,
            hist,
            capture: true,
        };
        let out = self.step_rows(std::slice::from_ref(&step))?;
        out.into_iter()
            .next()
            .and_then(|o| Some((o.logits, o.cross?)))
            .ok_or_else(|| LaneError::Device("no step output".into()))
    }

    fn step_rows(&mut self, rows: &[RowStep<'_, Self::Window>]) -> Result<Vec<RowOut>, LaneError> {
        self.step_here(rows)
    }
}

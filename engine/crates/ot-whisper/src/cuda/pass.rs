//! The alignment pass on the device (plan W1): each decoded window's teacher-forced sequence
//! runs as rows of one decode, row `p` feeding position `p` and attending to positions
//! `0..=p`, instead of one lane step per position.
//!
//! No kernel is new. The pass gives each kernel family of `DeviceDecoder` the geometry
//! that makes its rows one causal pass (the launchers take any rows, positions and cache rows the
//! buffers hold):
//!
//! | Kernels | Positions | A row `i = w · B + p` of window `w` at position `p` |
//! |---|---|---|
//! | `wdec_embed` | the block `B` | reads `tok[i][p]` and learned position `p` |
//! | `wdec_kv_write` | 1, `pos = 0` | writes slot `(layer, i)` of a cache of `rows` rows |
//! | `wdec_self_attn` | `B` | reads positions `j <= p` from cache row `hist[i][j] = w` at `j`: slot `(layer, w · B + j)`, the one row `w · B + j` wrote |
//! | `wdec_cross_*` | 1, `pos = 0` | groups of the quantum `q` rows of one window, `xslot` its slot; captures line `i` of the pass's `[rows][heads][pitch]` buffer |
//! | `wsearch_token_prob` | `B` | `tprob[i][p] = P(tok[i][p + 1])` |
//!
//! `walign_post` then reads the capture as `[windows][B][heads][pitch]`, its own item layout.
//! Each layer writes every row's K and V before any row attends, so row `p` attends to exactly
//! the keys and values step `p` of a stepwise teacher-forced run saw, in the same order, and every row of
//! every kernel is computed alone: the matrix and the probabilities are the stepwise run's,
//! bit for bit, given BI-1's row-count invariance of the products ([`super::invariant`]).
//!
//! A pass runs in chunks of the decoder scratch's rows (`live_chunks`); a row's earlier
//! positions are in its chunk or an earlier one, and the caches hold every chunk's keys.

use std::ops::Range;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};
use cudakit::element_count;
use half::f16;

use super::DeviceError;
use super::align::DeviceAligner;
use super::decoder::{Caches, DeviceDecoder, Feed};
use super::encoder::CrossSlots;
use super::model::DeviceModel;
use super::staging::{Staging, Way, words, words_mut};
use crate::align::AlignMatrix;
use crate::kernels::dec::{Capture, MAX_WIDTH, Rows, StepCall, StepShape};
use crate::kernels::search::align::{encode_items, pack};
use crate::kernels::search::{AlignBatch, AlignGeometry, ForcedGeometry, ForcedRows};
use crate::lane::AlignWindow;
use crate::lane::align::{PassGeometry, PassPlan, live_chunks, plan_passes};
use crate::lane::state::{LaneShape, flag};
use crate::observe::{Direction, Memory, TransferKind};
use crate::reference::search::Arithmetic;

/// Words between two arena buffers' starts are rounded up to this (16 bytes).
const ARENA_ALIGN: usize = 4;

/// Arena buffers of one word per row: `plen`, `xslot` (at most one per row), `zero`, `pos`,
/// `flags`, `kv_hist`.
const ROW_BUFFERS: usize = 6;

/// Where a pass's row state sits in the arena, in `i32` words: `tok` and `hist` `[rows][B]`,
/// `plen`, `zero`, `pos`, `flags` and `kv_hist` `[rows]`, `xslot` `[rows / q]`. Everything
/// before `kv_hist` is uploaded; `kv_hist` is what `wdec_kv_write` writes and nothing reads.
#[derive(Debug, Clone, PartialEq, Eq)]
struct Arena {
    tok: Range<usize>,
    hist: Range<usize>,
    plen: Range<usize>,
    xslot: Range<usize>,
    zero: Range<usize>,
    pos: Range<usize>,
    flags: Range<usize>,
    kv_hist: Range<usize>,
}

impl Arena {
    fn of(rows: usize, block: usize, quantum: usize) -> Self {
        let mut at = 0;
        let mut take = |n: usize| {
            let range = at..at + n;
            at = (at + n).next_multiple_of(ARENA_ALIGN);
            range
        };
        Self {
            tok: take(rows * block),
            hist: take(rows * block),
            plen: take(rows),
            xslot: take(rows / quantum),
            zero: take(rows),
            pos: take(rows),
            flags: take(rows),
            kv_hist: take(rows),
        }
    }

    /// Words uploaded: everything before `kv_hist`.
    fn uploaded(&self) -> usize {
        self.kv_hist.start
    }

    /// Words of the arena of a pass of up to `capacity` rows in blocks of up to `positions`.
    fn capacity(capacity: usize, positions: usize) -> Result<usize, DeviceError> {
        let tables = element_count("pass tables", &[2, capacity, positions])?;
        Ok(tables + ROW_BUFFERS * capacity + (ROW_BUFFERS + 2) * ARENA_ALIGN)
    }
}

/// The lengths of a lane's pass buffers.
struct PassLens {
    capacity: usize,
    arena: usize,
    cache: usize,
    capture: usize,
    tprob: usize,
}

impl PassLens {
    /// Passes of up to `shape.positions` rows (one window of every position, or several
    /// shorter ones), capturing `heads` heads in lines of `pitch`.
    fn of(shape: &LaneShape, heads: usize, pitch: usize) -> Result<Self, DeviceError> {
        let capacity = shape.positions;
        Ok(Self {
            capacity,
            arena: Arena::capacity(capacity, shape.positions)?,
            cache: element_count("pass cache", &[shape.layers, capacity, shape.d_model])?,
            capture: element_count("pass capture", &[capacity, heads, pitch])?,
            tprob: element_count("pass tprob", &[capacity, shape.positions])?,
        })
    }
}

/// The device buffers of a lane's alignment passes.
#[derive(Debug)]
pub(crate) struct PassBuffers {
    capacity: usize,
    positions: usize,
    /// The row state of a pass ([`Arena`]).
    state: CudaSlice<i32>,
    /// Page-locked: the row state going up.
    state_up: Staging<i32>,
    /// `[layers][rows][d]`: each pass row's keys (`[layers][windows][B][d]` as the attention
    /// reads them).
    kc: CudaSlice<u16>,
    /// The values, the same.
    vc: CudaSlice<u16>,
    /// `[rows][heads][pitch]` FP16: the alignment heads of each pass row.
    capture: CudaSlice<u16>,
    /// `[rows][B]`: at row `i`'s position `p`, the probability of the token at `p + 1`.
    tprob: CudaSlice<f32>,
    /// Page-locked: the probabilities coming home.
    host_tprob: Staging<f32>,
}

impl PassBuffers {
    /// The buffers of a lane of `shape` capturing `heads` heads in lines of `pitch`.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a size that overflows; the driver's allocation error.
    pub(crate) fn new(
        stream: &Arc<CudaStream>,
        shape: &LaneShape,
        heads: usize,
        pitch: usize,
    ) -> Result<Self, DeviceError> {
        let lens = PassLens::of(shape, heads, pitch)?;
        Ok(Self {
            capacity: lens.capacity,
            positions: shape.positions,
            state: stream.alloc_zeros(lens.arena)?,
            state_up: Staging::new(stream, lens.arena, Way::Upload)?,
            kc: stream.alloc_zeros(lens.cache)?,
            vc: stream.alloc_zeros(lens.cache)?,
            capture: stream.alloc_zeros(lens.capture)?,
            tprob: stream.alloc_zeros(lens.tprob)?,
            host_tprob: Staging::new(stream, lens.tprob, Way::Download)?,
        })
    }

    /// Device bytes [`Self::new`] allocates, for the VRAM lease.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a size that overflows.
    pub(crate) fn bytes(shape: &LaneShape, heads: usize, pitch: usize) -> Result<u64, DeviceError> {
        let l = PassLens::of(shape, heads, pitch)?;
        Ok(((l.arena + l.tprob) * 4 + (2 * l.cache + l.capture) * 2) as u64)
    }

    /// Rows one pass lays out.
    #[must_use]
    pub(crate) fn capacity(&self) -> usize {
        self.capacity
    }
}

/// What a pass runs on: the model, the lane's decoder and the windows' cross K/V.
struct PassDevice<'d, 'r> {
    model: &'d DeviceModel<'r>,
    decoder: &'d mut DeviceDecoder,
    xkv: &'d CrossSlots,
}

impl DeviceAligner {
    /// Aligns `windows` in passes of rows over `decoder`, reading each window's encoder output
    /// from its slot of `xkv`, and waits for the device: each window's matrix of its item and
    /// the probability of each text token, in order.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for a window that does not fit a pass or a slot outside the lane;
    /// cudakit's or the driver's error when a launch or a copy fails.
    pub(crate) fn align(
        &mut self,
        model: &DeviceModel<'_>,
        decoder: &mut DeviceDecoder,
        xkv: &CrossSlots,
        windows: &[AlignWindow],
    ) -> Result<Vec<AlignMatrix>, DeviceError> {
        let geometry = PassGeometry::new(self.pass.capacity, decoder.scratch_rows(), MAX_WIDTH);
        let tokens: Vec<usize> = windows.iter().map(|w| w.sequence.len()).collect();
        let plans =
            plan_passes(&tokens, geometry).map_err(|e| DeviceError::Shape(e.to_string()))?;
        let mut out = Vec::with_capacity(windows.len());
        let mut device = PassDevice {
            model,
            decoder,
            xkv,
        };
        for plan in plans {
            let pass = &windows[plan.windows.clone()];
            out.extend(self.run_pass(&mut device, pass, (&plan, geometry))?);
        }
        Ok(out)
    }

    /// One pass: its row state up, its chunks, the post-processing and the copies home.
    fn run_pass(
        &mut self,
        device: &mut PassDevice<'_, '_>,
        windows: &[AlignWindow],
        (plan, geometry): (&PassPlan, PassGeometry),
    ) -> Result<Vec<AlignMatrix>, DeviceError> {
        let model = device.model;
        let stream = model.runtime().stream();
        let (block, rows) = (plan.block, plan.rows());
        if block > self.pass.positions || rows > self.pass.capacity {
            return Err(DeviceError::Shape(format!(
                "a pass of {rows} rows in blocks of {block} for buffers of {} rows",
                self.pass.capacity
            )));
        }
        let arena = Arena::of(rows, block, geometry.quantum);
        self.write_state(windows, &arena, block, geometry.quantum)?;
        let up = arena.uploaded();
        self.pass
            .state_up
            .upload(stream, 0, &mut self.pass.state.slice_mut(..up))?;
        model.observer().transfer(
            Direction::H2d,
            TransferKind::Tokens,
            (up * 4) as u64,
            Memory::Pinned,
        );
        let tokens: Vec<usize> = windows.iter().map(|w| w.sequence.len()).collect();
        for chunk in live_chunks(&tokens, block, geometry) {
            let layout = (&arena, windows.len(), block, geometry.quantum);
            self.run_chunk(device, layout, chunk)?;
        }
        self.read_pass(stream, windows, block)
    }

    /// The host image of the pass's row state, into the upload staging.
    fn write_state(
        &mut self,
        windows: &[AlignWindow],
        arena: &Arena,
        block: usize,
        quantum: usize,
    ) -> Result<(), DeviceError> {
        let word =
            |v: usize| i32::try_from(v).map_err(|_| DeviceError::Shape(format!("{v} past an i32")));
        let live = i32::from_ne_bytes((flag::ACTIVE | flag::FORCED | flag::CAPTURE).to_ne_bytes());
        let host = self.pass.state_up.write()?;
        let host = host
            .get_mut(..arena.uploaded())
            .ok_or_else(|| DeviceError::Shape("a pass's row state past its staging".into()))?;
        for (w, window) in windows.iter().enumerate() {
            let (n, wi, slot) = (window.sequence.len(), word(w)?, word(window.slot)?);
            let mut sequence = Vec::with_capacity(block);
            for j in 0..block {
                sequence.push(
                    window
                        .sequence
                        .get(j)
                        .map_or(Ok(-1), |t| word(*t as usize))?,
                );
            }
            for p in 0..block {
                let i = w * block + p;
                host[arena.tok.start + i * block..][..block].copy_from_slice(&sequence);
                host[arena.hist.start + i * block..][..block].fill(wi);
                host[arena.plen.start + i] = word(n)?;
                host[arena.zero.start + i] = 0;
                host[arena.pos.start + i] = word(p)?;
                host[arena.flags.start + i] = if p < n { live } else { 0 };
            }
            for g in w * block / quantum..(w + 1) * block / quantum {
                host[arena.xslot.start + g] = slot;
            }
        }
        Ok(())
    }

    /// Rows `chunk` of a pass of `windows` windows in blocks of `block`, cross-attention groups
    /// of `quantum` rows: the decoder, then the token probabilities.
    fn run_chunk(
        &mut self,
        device: &mut PassDevice<'_, '_>,
        (arena, windows, block, quantum): (&Arena, usize, usize, usize),
        chunk: Range<usize>,
    ) -> Result<(), DeviceError> {
        let PassDevice {
            model,
            decoder,
            xkv,
        } = device;
        let dims = model.dims();
        let (d, layers) = (dims.d_model, dims.decoder_layers);
        let (c0, c1, m) = (chunk.start, chunk.end, chunk.len());
        let rows = windows * block;
        let shape = |positions| StepShape {
            rows: m,
            width: quantum,
            lane_rows: m,
            positions,
            d,
            layers,
        };
        let (heads, pitch) = (self.heads, self.pitch);
        let pass = &mut self.pass;
        {
            let (fixed, mut written) = pass.state.split_at_mut(arena.kv_hist.start);
            let fixed = fixed.as_view();
            let tok = fixed.slice(arena.tok.start + c0 * block..arena.tok.start + c1 * block);
            let hist = fixed.slice(arena.hist.start + c0 * block..arena.hist.start + c1 * block);
            let pos = fixed.slice(arena.pos.start + c0..arena.pos.start + c1);
            let zero = fixed.slice(arena.zero.start + c0..arena.zero.start + c1);
            let flag_words = fixed.slice(arena.flags.start + c0..arena.flags.start + c1);
            let flags = words(&flag_words)?;
            let xslot =
                fixed.slice(arena.xslot.start + c0 / quantum..arena.xslot.start + c1 / quantum);
            let at_positions = StepCall {
                rows: Rows {
                    tok: &tok,
                    pos: &pos,
                    flags: &flags,
                },
                shape: shape(block),
                layer: 0,
            };
            let flat = StepCall {
                rows: Rows {
                    tok: &zero,
                    pos: &zero,
                    flags: &flags,
                },
                shape: shape(1),
                layer: 0,
            };
            let aslot = self.aslot.as_view();
            let mut capture = pass
                .capture
                .slice_mut(c0 * heads * pitch..c1 * heads * pitch);
            let cache = layers * rows * d;
            let mut feed = Feed {
                rows: m,
                embed: at_positions,
                kv: flat,
                attn: at_positions,
                cross: flat,
                xslot: &xslot,
                caches: Caches {
                    kc: pass.kc.slice_mut(..cache),
                    vc: pass.vc.slice_mut(..cache),
                    rows: windows,
                    kv_first: c0 * d,
                    kv_rows: rows,
                    kv_hist: written.slice_mut(c0..c1),
                    attn_hist: Some(hist),
                },
                capture: Some(Capture {
                    aslot: &aslot,
                    rows: m,
                    stride: 1,
                    heads,
                    pitch,
                    align: &mut capture,
                }),
            };
            decoder.decode(model, xkv, &mut feed)?;
        }
        let rules = decoder.rules();
        let geo = ForcedGeometry {
            rows: m,
            positions: block,
            vocab: dims.vocab_size,
            eot: rules.special.eot,
            f16_scores: rules.arithmetic == Arithmetic::F16,
        };
        let (fixed, mut moved) = pass.state.split_at_mut(arena.pos.start);
        let fixed = fixed.as_view();
        let (mut pos, mut flags) = moved.split_at_mut(arena.flags.start - arena.pos.start);
        let mut flags = flags.slice_mut(c0..c1);
        let mut forced = ForcedRows {
            tok: fixed.slice(arena.tok.start + c0 * block..arena.tok.start + c1 * block),
            pos: pos.slice_mut(c0..c1),
            plen: fixed.slice(arena.plen.start + c0..arena.plen.start + c1),
            flags: words_mut(&mut flags)?,
            tprob: pass.tprob.slice_mut(c0 * block..c1 * block),
        };
        decoder.token_prob(model, &mut forced, &geo)
    }

    /// The post-processing of a finished pass and its copies home: each window's matrix and
    /// its text tokens' probabilities.
    fn read_pass(
        &mut self,
        stream: &Arc<CudaStream>,
        windows: &[AlignWindow],
        block: usize,
    ) -> Result<Vec<AlignMatrix>, DeviceError> {
        let (heads, pitch) = (self.heads, self.pitch);
        let rows = windows.len() * block;
        let items: Vec<_> = windows.iter().map(|w| w.item).collect();
        let (placed, cells) = pack(&items);
        let words = encode_items(&placed)?;
        if words.len() > self.items.len() || cells > self.out.len() {
            return Err(DeviceError::Shape(format!(
                "{} items of {cells} cells for buffers of {} words and {} cells",
                placed.len(),
                self.items.len(),
                self.out.len()
            )));
        }
        self.items_up.write()?[..words.len()].copy_from_slice(&words);
        self.items_up
            .upload(stream, 0, &mut self.items.slice_mut(..words.len()))?;
        let mut capture = self.pass.capture.slice_mut(..rows * heads * pitch);
        let items_view = self.items.slice(..words.len());
        let batch = AlignBatch {
            geo: AlignGeometry {
                items: windows.len(),
                heads,
                positions: block,
                pitch,
            },
            items: &items_view,
            placed: &placed,
            post: self.post,
        };
        let mut matrix = self.out.slice_mut(..cells);
        self.kernels
            .post(stream, &mut capture, &batch, &mut matrix)?;
        self.host_out.download(stream, &self.out.slice(..cells))?;
        self.pass
            .host_tprob
            .download(stream, &self.pass.tprob.slice(..rows * block))?;
        let (values, probs) = (self.host_out.read()?, self.pass.host_tprob.read()?);
        Ok(windows
            .iter()
            .zip(&placed)
            .enumerate()
            .map(|(w, (window, placed))| {
                let item = window.item;
                let text = item.rows().saturating_sub(1);
                let cells = &values[placed.offset..placed.offset + item.rows() * item.frames];
                AlignMatrix {
                    rows: item.rows(),
                    frames: item.frames,
                    values: cells.iter().map(|b| f16::from_bits(*b).to_f32()).collect(),
                    text_token_probs: (item.first..item.first + text)
                        .map(|p| probs[(w * block + p) * block + p])
                        .collect(),
                }
            })
            .collect())
    }
}

#[cfg(test)]
mod tests {
    use super::Arena;

    #[test]
    fn the_arena_keeps_the_uploaded_state_before_what_the_kernels_write() {
        let a = Arena::of(16, 8, 8);
        assert_eq!(a.tok, 0..128);
        assert_eq!(a.hist, 128..256);
        assert_eq!(a.plen, 256..272);
        assert_eq!(a.xslot, 272..274);
        assert_eq!(a.zero, 276..292);
        assert_eq!(a.kv_hist.start, a.uploaded());
        assert!(a.flags.end <= a.kv_hist.start && a.pos.end <= a.flags.start);
        for r in [
            &a.tok, &a.hist, &a.plen, &a.xslot, &a.zero, &a.pos, &a.flags, &a.kv_hist,
        ] {
            assert_eq!(r.start % 4, 0, "{r:?} is not 16-byte aligned");
        }
        assert!(a.kv_hist.end <= Arena::capacity(16, 8).unwrap_or(0));
    }
}

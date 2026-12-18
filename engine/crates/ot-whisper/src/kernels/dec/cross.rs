//! The cross-attention launches of [`DecoderStep`]: `wdec_cross_scores`, `wdec_cross_pv` and
//! `wdec_cross_combine`, with their scratch buffers. Host reference:
//! [`crate::reference::dec::cross_attn`].

use std::sync::Arc;

use cudakit::cudarc::driver::{
    CudaSlice, CudaStream, CudaView, CudaViewMut, DevicePtr, LaunchConfig, PushKernelArg,
};
use cudakit::{Error, check_len, element_count};

use super::{ATTN_THREADS, DecoderStep, HEAD_DIM, StepCall, StepShape, check_layer, check_rows};
use crate::kernels::launch::{check_quads, u32_of, words};
use crate::xkv::XkvLayout;

pub(super) const SCORES: &str = "wdec_cross_scores";
pub(super) const PV: &str = "wdec_cross_pv";
pub(super) const COMBINE: &str = "wdec_cross_combine";

/// Encoder frames per chunk (the kernels' `CHUNK`).
const CHUNK: usize = 64;

/// Most rows per group the cross-attention kernels hold (the kernels' `MAX_WIDTH`).
pub(crate) const MAX_WIDTH: usize = 8;

/// The windows' cross K/V: the lane's slots and each group's slot.
#[derive(Debug, Clone, Copy)]
pub struct Cross<'a> {
    /// The slots, FP16 in [`XkvLayout`].
    pub xkv: &'a CudaView<'a, u16>,
    /// Their geometry.
    pub layout: XkvLayout,
    /// `xslot`, the slot of each group, `[lane_rows / width]`.
    pub xslot: &'a CudaView<'a, i32>,
}

/// Where the alignment heads' probabilities of rows with `CAPTURE` go: lane row `r` that `stride`
/// divides, with `a = r / stride < rows`, at position `p`, capture head
/// `aslot[layer · heads + head] = k >= 0`, to line `(a · positions + p) · heads + k` of `align`,
/// lines of `pitch` FP16 values. Stride 1 captures every row (an alignment pass's buffer,
/// `cuda::pass`); stride `width` each group's first row (a lane's decode capture, one row per
/// group, `cuda::align`).
#[derive(Debug)]
pub struct Capture<'a, 'b> {
    /// Capture head of each `(layer, head)`, or -1, `[layers · heads]`.
    pub aslot: &'a CudaView<'a, i32>,
    /// Capture rows the buffer holds.
    pub rows: usize,
    /// Lane rows per capture row, at least 1: row `r` captures to row `r / stride` when
    /// `stride` divides it.
    pub stride: usize,
    /// Capture heads per position.
    pub heads: usize,
    /// FP16 values per line, at least the frame count.
    pub pitch: usize,
    /// The buffer, `[rows][positions][heads][pitch]`.
    pub align: &'b mut CudaViewMut<'b, u16>,
}

/// The scratch of one cross-attention: scores `[rows][heads][frames]`, chunk statistics
/// `[rows][heads][chunks][2]` and chunk outputs `[rows][heads][chunks][64]`, FP32. One per lane,
/// sized for its largest step; it holds nothing between calls.
#[derive(Debug)]
pub struct CrossScratch {
    scores: CudaSlice<f32>,
    stat: CudaSlice<f32>,
    part: CudaSlice<f32>,
    rows: usize,
    heads: usize,
    frames: usize,
}

impl CrossScratch {
    /// Scratch for up to `rows` rows of `heads` heads over `frames` frames.
    ///
    /// # Errors
    ///
    /// [`Error::DimensionOverflow`] for a size that overflows; the driver's allocation error.
    pub fn new(
        stream: &Arc<CudaStream>,
        rows: usize,
        heads: usize,
        frames: usize,
    ) -> Result<Self, Error> {
        let chunks = frames.div_ceil(CHUNK);
        let [scores, stat, part] = Self::lens(rows, heads, frames, chunks)?;
        Ok(Self {
            scores: stream.alloc_zeros(scores)?,
            stat: stream.alloc_zeros(stat)?,
            part: stream.alloc_zeros(part)?,
            rows,
            heads,
            frames,
        })
    }

    /// Device bytes [`Self::new`] allocates, for the VRAM lease.
    ///
    /// # Errors
    ///
    /// [`Error::DimensionOverflow`] for a size that overflows.
    pub(crate) fn bytes(rows: usize, heads: usize, frames: usize) -> Result<u64, Error> {
        let lens = Self::lens(rows, heads, frames, frames.div_ceil(CHUNK))?;
        Ok(lens.iter().map(|n| *n as u64 * 4).sum())
    }

    /// The scores, chunk statistics and chunk outputs, copied to the host: the byte comparison
    /// of a kernel change against the build before it (`tests/cross_bw_gpu.rs`).
    ///
    /// # Errors
    ///
    /// The driver's copy error.
    #[doc(hidden)]
    pub fn to_host(&self, stream: &Arc<CudaStream>) -> Result<[Vec<f32>; 3], Error> {
        Ok([
            stream.clone_dtoh(&self.scores)?,
            stream.clone_dtoh(&self.stat)?,
            stream.clone_dtoh(&self.part)?,
        ])
    }

    fn lens(rows: usize, heads: usize, frames: usize, chunks: usize) -> Result<[usize; 3], Error> {
        Ok([
            element_count("wdec scores", &[rows, heads, frames])?,
            element_count("wdec stat", &[rows, heads, chunks, 2])?,
            element_count("wdec part", &[rows, heads, chunks, HEAD_DIM])?,
        ])
    }
}

/// Checks the slots against the step and returns the chunk count.
fn check_cross(cross: &Cross<'_>, shape: &StepShape) -> Result<usize, Error> {
    let layout = &cross.layout;
    check_len("wdec cross head width", HEAD_DIM, layout.head_dim)?;
    check_len("wdec cross heads", shape.heads(), layout.heads)?;
    check_len("wdec cross layers", shape.layers, layout.layers)?;
    check_len(
        "wdec xkv",
        element_count("wdec xkv", &[layout.slots, layout.slot_elements()])?,
        cross.xkv.len(),
    )?;
    check_len(
        "wdec xslot",
        shape.lane_rows / shape.width,
        cross.xslot.len(),
    )?;
    Ok(layout.frames.div_ceil(CHUNK))
}

/// FP16 values a [`Capture`] buffer holds, `[rows][positions][heads][pitch]`: exactly
/// what [`DecoderStep::cross_attn`] requires of `align`. Zero rows make an empty buffer, which the
/// device allocator refuses, so a lane with no capture rows passes no [`Capture`] at all.
///
/// # Errors
///
/// [`Error::DimensionOverflow`] when the count overflows.
pub(crate) fn capture_len(
    rows: usize,
    positions: usize,
    heads: usize,
    pitch: usize,
) -> Result<usize, Error> {
    element_count("wdec align", &[rows, positions, heads, pitch])
}

/// Checks a capture against the step: `(aslot, align)` pointers, lengths and the three values.
fn check_capture(capture: &Capture<'_, '_>, shape: &StepShape, frames: usize) -> Result<(), Error> {
    check_len(
        "wdec capture aslot",
        shape.layers * shape.heads(),
        capture.aslot.len(),
    )?;
    let spans = capture
        .rows
        .checked_mul(capture.stride)
        .filter(|n| capture.stride > 0 && *n <= shape.lane_rows);
    if capture.pitch < frames || spans.is_none() {
        return Err(Error::DimensionOverflow {
            context: "wdec capture: pitch below the frames, a zero stride, or capture rows past the lane",
            value: capture.pitch,
        });
    }
    check_len(
        "wdec capture align",
        capture_len(capture.rows, shape.positions, capture.heads, capture.pitch)?,
        capture.align.len(),
    )
}

impl DecoderStep {
    /// Cross-attention of every live stepped row over its group's window (`xslot[r / width]`)
    /// for decoder layer `layer`, each 64-frame chunk of the window's K and V read once per group
    /// of `width <= MAX_WIDTH` rows: `q` `[rows][d]` to `out` `[rows][d]` FP16, with the
    /// probabilities of the alignment heads written to `capture` for rows that ask. Three
    /// launches: scores, probabilities times values per chunk, and the sum of the chunks.
    ///
    /// # Errors
    ///
    /// [`Error::BufferLength`] or [`Error::DimensionOverflow`] for a buffer or a scratch that
    /// does not match `shape`; [`Error::Unsupported`] for slots the kernels cannot read as
    /// 16-byte quads (a view at an offset that is not 16-byte aligned); a launch error.
    #[expect(
        clippy::too_many_arguments,
        reason = "the three kernels' inputs, scratch, capture and output; another struct would only rename them"
    )]
    pub(crate) fn cross_attn(
        &self,
        stream: &CudaStream,
        call: &StepCall<'_>,
        inputs: (&CudaView<'_, u16>, &Cross<'_>),
        scratch: &mut CrossScratch,
        capture: Option<&mut Capture<'_, '_>>,
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), Error> {
        self.cross_attn_observed(stream, call, inputs, scratch, capture, out, &mut |_| Ok(()))
    }

    /// [`Self::cross_attn`], calling `after(kernel)` once each launch is queued with the
    /// kernel's entry name, so a caller can record an event between the three kernels: the
    /// per-kernel bandwidth harness of `tests/cross_bw_gpu.rs`. Not a runtime option.
    ///
    /// # Errors
    ///
    /// As [`Self::cross_attn`], and `after`'s error.
    #[doc(hidden)]
    #[expect(
        clippy::too_many_arguments,
        reason = "the three kernels' inputs, scratch, capture and output; another struct would only rename them"
    )]
    #[expect(
        clippy::too_many_lines,
        reason = "three launches whose argument lists mirror their kernels"
    )]
    pub fn cross_attn_observed(
        &self,
        stream: &CudaStream,
        call: &StepCall<'_>,
        (q, cross): (&CudaView<'_, u16>, &Cross<'_>),
        scratch: &mut CrossScratch,
        capture: Option<&mut Capture<'_, '_>>,
        out: &mut CudaViewMut<'_, u16>,
        after: &mut dyn FnMut(&'static str) -> Result<(), Error>,
    ) -> Result<(), Error> {
        let (rows, shape, layer) = (&call.rows, &call.shape, call.layer);
        check_rows(rows, shape)?;
        check_layer(layer, shape)?;
        if shape.width > MAX_WIDTH {
            return Err(Error::DimensionOverflow {
                context: "wdec cross-attention rows per group (at most 8)",
                value: shape.width,
            });
        }
        let chunks = check_cross(cross, shape)?;
        check_quads(
            "wdec xkv, read as 16-byte quads",
            cross.xkv.device_ptr(stream).0,
            cross.xkv.len() * 2,
        )?;
        let (heads, frames) = (shape.heads(), cross.layout.frames);
        let activations = element_count("wdec cross", &[shape.rows, shape.d])?;
        check_len("wdec cross q", activations, q.len())?;
        check_len("wdec cross out", activations, out.len())?;
        if scratch.rows < shape.rows || scratch.heads != heads || scratch.frames != frames {
            return Err(Error::DimensionOverflow {
                context: "wdec cross scratch: too few rows, or another model",
                value: shape.rows,
            });
        }
        if let Some(c) = &capture {
            check_capture(c, shape, frames)?;
        }
        if shape.rows == 0 {
            return Ok(());
        }
        let [n_scores, n_stat, n_part] = CrossScratch::lens(shape.rows, heads, frames, chunks)?;
        let (mut scores, mut stat, mut part) = (
            scratch.scores.slice_mut(..n_scores),
            scratch.stat.slice_mut(..n_stat),
            scratch.part.slice_mut(..n_part),
        );
        let geometry = [
            u32_of("d", shape.d)?,
            u32_of("frames", frames)?,
            u32_of("width", shape.width)?,
            u32_of("slots", cross.layout.slots)?,
            u32_of("layers", shape.layers)?,
            u32_of("layer", layer)?,
            u32_of("positions", shape.positions)?,
        ];
        let state = [
            rows.pos.len() as u64,
            rows.flags.len() as u64,
            cross.xslot.len() as u64,
            words("wdec xkv", cross.xkv.len())?,
        ];
        let grid = LaunchConfig {
            grid_dim: (
                u32_of("chunks", chunks)?,
                u32_of("heads", heads)?,
                u32_of("wdec groups", shape.rows / shape.width)?,
            ),
            block_dim: (ATTN_THREADS, 1, 1),
            shared_mem_bytes: 0,
        };

        let q_len = q.len() as u64;
        let (scores_len, stat_len) = (n_scores as u64, n_stat as u64);
        let mut launch = stream.launch_builder(&self.scores);
        launch
            .arg(q)
            .arg(&q_len)
            .arg(rows.pos)
            .arg(&state[0])
            .arg(rows.flags)
            .arg(&state[1])
            .arg(cross.xslot)
            .arg(&state[2])
            .arg(cross.xkv)
            .arg(&state[3])
            .arg(&mut scores)
            .arg(&scores_len)
            .arg(&mut stat)
            .arg(&stat_len);
        for value in &geometry {
            launch.arg(value);
        }
        // SAFETY: `wdec_cross_scores(q: &[u16], pos: &[i32], flags: &[u32], xslot: &[i32], xkv:
        // &[u32], scores: DisjointSlice<f32>, stat: DisjointSlice<f32>, d, frames, width, slots,
        // layers, layer, positions: u32)`, each slice as pointer and u64 length (`xkv` in words);
        // the slots match the step's model and the scratch holds the stepped rows; grid
        // (chunks, heads, groups) of 128 threads with `width <= 8` rows per group, each block
        // writing its own chunk of its group's rows; `xkv` was checked to be 16-byte aligned and
        // whole quads, as the kernel reads it.
        unsafe { launch.launch(grid) }?;
        after(SCORES)?;

        let (null, empty) = (0u64, 0u64);
        let (capture_rows, stride, capture_heads, pitch, aslot_len, align_len) = match &capture {
            Some(c) => (
                c.rows,
                c.stride,
                c.heads,
                c.pitch,
                c.aslot.len(),
                c.align.len(),
            ),
            None => (0, 1, 0, 0, 0, 0),
        };
        let capture_values = [
            u32_of("capture rows", capture_rows)?,
            u32_of("capture stride", stride)?,
            u32_of("capture heads", capture_heads)?,
            u32_of("align pitch", pitch)?,
        ];
        let (aslot_len, align_len, part_len) = (aslot_len as u64, align_len as u64, n_part as u64);
        let (scores, stat) = (scores.as_view(), stat.as_view());
        let mut launch = stream.launch_builder(&self.pv);
        launch
            .arg(&scores)
            .arg(&scores_len)
            .arg(&stat)
            .arg(&stat_len)
            .arg(rows.pos)
            .arg(&state[0])
            .arg(rows.flags)
            .arg(&state[1])
            .arg(cross.xslot)
            .arg(&state[2])
            .arg(cross.xkv)
            .arg(&state[3]);
        match capture {
            Some(c) => {
                launch.arg(c.aslot).arg(&aslot_len);
                launch.arg(&mut part).arg(&part_len);
                launch.arg(&mut *c.align).arg(&align_len);
            }
            None => {
                launch.arg(&null).arg(&empty);
                launch.arg(&mut part).arg(&part_len);
                launch.arg(&null).arg(&empty);
            }
        }
        for value in geometry.iter().chain(&capture_values) {
            launch.arg(value);
        }
        // SAFETY: `wdec_cross_pv(scores: &[f32], stat: &[f32], pos: &[i32], flags: &[u32],
        // xslot: &[i32], xkv: &[u32], aslot: &[i32], part: DisjointSlice<f32>, align:
        // DisjointSlice<u16>, d, frames, width, slots, layers, layer, positions, capture_rows,
        // capture_stride, capture_heads, align_pitch: u32)`, each slice as pointer and u64 length. Without a
        // capture `aslot` and `align` are empty, so the kernel writes no probability; with one
        // they were checked against the step. The scores and statistics were written by the
        // launch before on the same stream.
        unsafe { launch.launch(grid) }?;
        after(PV)?;

        let chunks32 = u32_of("chunks", chunks)?;
        let (rows_state, out_len) = (
            [rows.pos.len() as u64, rows.flags.len() as u64],
            out.len() as u64,
        );
        let part = part.as_view();
        let mut launch = stream.launch_builder(&self.combine);
        launch
            .arg(&part)
            .arg(&part_len)
            .arg(rows.pos)
            .arg(&rows_state[0])
            .arg(rows.flags)
            .arg(&rows_state[1])
            .arg(out)
            .arg(&out_len)
            .arg(&geometry[0])
            .arg(&chunks32)
            .arg(&geometry[6]);
        let grid = LaunchConfig {
            grid_dim: (u32_of("heads", heads)?, u32_of("wdec rows", shape.rows)?, 1),
            block_dim: (u32_of("head width", HEAD_DIM)?, 1, 1),
            shared_mem_bytes: 0,
        };
        // SAFETY: `wdec_cross_combine(part: &[f32], pos: &[i32], flags: &[u32], out:
        // DisjointSlice<u16>, d, chunks, positions: u32)`, each slice as pointer and u64 length;
        // `out` holds the stepped rows; grid (heads, rows) of 64 threads, one per column.
        unsafe { launch.launch(grid) }?;
        after(COMBINE)
    }
}

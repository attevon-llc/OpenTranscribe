//! Kernel-leg cases of the `wdec` area: every step kernel against [`crate::reference::dec`] on a
//! turbo-sized lane (width 1280, 20 heads, 448 positions, 1,500 frames) with groups of `W` ∈
//! {1, 5, 8} rows at mixed positions (0 and 447 included), a done row, an idle row and capture
//! on two rows; and the skinny GEMMs (`gemv.rs`).

pub mod gemv;

use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaStream};

use super::{LegError, LegRow, judge, judge_f16, magnitudes, upload};
use crate::kernels::WhisperRuntime;
use crate::kernels::dec::{
    Cache, CacheMut, Capture, Counters, Cross, CrossScratch, DecoderStep, Embedding, Rows,
    StepCall, StepShape,
};
use crate::lane::state::flag;
use crate::parity::{Agreement, Scale, ToleranceFile};
use crate::reference::dec as reference;
use crate::reference::enc::round_f16;
use crate::reference::scale as reference_scale;
use crate::xkv::XkvLayout;

/// Turbo's width (20 heads).
pub(crate) const D: usize = 1280;
/// Positions per row.
pub const POSITIONS: usize = 448;
/// Encoder frames per window.
pub const FRAMES: usize = 1500;
/// Groups in the lane, and K/V slots.
pub(crate) const GROUPS: usize = 3;
/// Decoder layers in the caches; the cases run layer 1.
pub(crate) const LAYERS: usize = 2;
/// The layer the cases run.
pub const LAYER: usize = 1;
/// Token embedding rows.
const VOCAB: usize = 4096;
/// Capture rows of the buffer, capture heads, and the capture line pitch.
const CAPTURE_ROWS: usize = 2;
const CAPTURE_HEADS: usize = 2;
const PITCH: usize = 1504;

/// Deterministic FP16 values (held in `f32`) uniform in `[-scale, scale)`: splitmix64 of
/// `(seed, i)`. Unlike a smooth sequence, queries and keys drawn from it are uncorrelated, so a
/// softmax over them is not one-hot and a wrong or missing key shows.
#[must_use]
pub fn fp16_uniform(len: usize, seed: u32, scale: f32) -> Vec<f32> {
    (0..len as u64)
        .map(|i| {
            let mut z = (u64::from(seed) << 32 ^ i).wrapping_add(0x9e37_79b9_7f4a_7c15);
            z = (z ^ (z >> 30)).wrapping_mul(0xbf58_476d_1ce4_e5b9);
            z = (z ^ (z >> 27)).wrapping_mul(0x94d0_49bb_1331_11eb);
            z ^= z >> 31;
            let unit = (z >> 40) as f32 / (1u64 << 24) as f32;
            round_f16(scale * (2.0 * unit - 1.0))
        })
        .collect()
}

/// The history table in which every row holds its own positions, `[lane_rows][positions]`.
#[must_use]
pub(crate) fn own_history(s: &StepShape) -> Vec<i32> {
    (0..s.lane_rows * s.positions)
        .map(|i| (i / s.positions) as i32)
        .collect()
}

/// A history table in which every row's earlier positions are held by other rows of its group,
/// the way beams share prefixes: `hist[r][j]` for `j < pos[r]` picks a row of `r`'s group
/// pseudo-randomly, and `hist[r][pos[r]] = r`.
#[must_use]
pub(crate) fn shared_history(s: &StepShape, pos: &[i32]) -> Vec<i32> {
    let mut hist = own_history(s);
    for (r, p) in pos.iter().enumerate() {
        let group = r / s.width * s.width;
        for j in 0..usize::try_from(*p).unwrap_or(0) {
            hist[r * s.positions + j] = (group + (r * 7 + j * 13 + 3) % s.width) as i32;
        }
    }
    hist
}

/// The lane of a case with groups of `width`: its shape, and each row's position and flags, at
/// mixed positions (0 and 447 included) with a done row, an idle row and capture on rows 0 and
/// 1 and on the first row of group 1.
#[must_use]
pub fn lane_rows(width: usize) -> (StepShape, Vec<i32>, Vec<u32>) {
    let rows = GROUPS * width;
    let shape = StepShape {
        rows,
        width,
        lane_rows: rows,
        positions: POSITIONS,
        d: D,
        layers: LAYERS,
    };
    let mut pos: Vec<i32> = (0..rows)
        .map(|r| ((r * 97 + 13) % POSITIONS) as i32)
        .collect();
    pos[rows - 1] = (POSITIONS - 1) as i32;
    let mut flags = vec![flag::ACTIVE; rows];
    flags[0] |= flag::CAPTURE;
    if rows > 3 {
        pos[1] = 0;
        flags[1] |= flag::CAPTURE;
        flags[2] |= flag::DONE;
        flags[3] = 0;
        flags[width] |= flag::CAPTURE;
    }
    (shape, pos, flags)
}

/// `(seed, W)` of the step cases.
pub const CASES: [(u32, usize); 3] = [(40, 1), (50, 5), (60, 8)];

/// The K/V slot of each group in the cross-attention cases.
pub const XSLOT: [i32; GROUPS] = [2, 0, 1];

/// The self-attention case's host inputs, before `wdec_kv_write`.
pub struct SelfInputs {
    /// Keys, `[layers][lane_rows][positions][d]`.
    pub kc: Vec<f32>,
    /// Values, as `kc`.
    pub vc: Vec<f32>,
    /// The step's fused Q, K, V, `[rows][3d]`.
    pub qkv: Vec<f32>,
    /// The history table, earlier positions held by other rows of the group as beams share
    /// prefixes (`shared_history`).
    pub hist: Vec<i32>,
}

impl std::fmt::Debug for SelfInputs {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("SelfInputs")
            .field("kc", &self.kc.len())
            .field("vc", &self.vc.len())
            .field("qkv", &self.qkv.len())
            .field("hist", &self.hist.len())
            .finish_non_exhaustive()
    }
}

/// The self-attention case's inputs for the lane `s` at positions `pos`.
#[must_use]
pub fn self_inputs(s: &StepShape, pos: &[i32], seed: u32) -> SelfInputs {
    let cache_len = LAYERS * s.lane_rows * POSITIONS * D;
    SelfInputs {
        kc: fp16_uniform(cache_len, seed + 2, 2.0),
        vc: fp16_uniform(cache_len, seed + 3, 2.0),
        qkv: fp16_uniform(s.rows * 3 * D, seed + 4, 2.0),
        hist: shared_history(s, pos),
    }
}

/// The cross-attention case's slot layout, its slots' K/V and the queries `[rows][d]`.
#[must_use]
pub fn cross_inputs(s: &StepShape, seed: u32) -> (XkvLayout, Vec<f32>, Vec<f32>) {
    let layout = XkvLayout {
        slots: GROUPS,
        layers: LAYERS,
        heads: s.heads(),
        frames: FRAMES,
        head_dim: 64,
    };
    let xkv = fp16_uniform(GROUPS * layout.slot_elements(), seed + 5, 2.0);
    (layout, xkv, fp16_uniform(s.rows * D, seed + 6, 2.0))
}

/// Bit-equality of integer state as an agreement the *exact* class judges: zero FP16 steps when
/// every element is equal, an unpassable distance otherwise.
fn exact<T: PartialEq + Copy + Into<f64>>(actual: &[T], expected: &[T]) -> Agreement {
    let differing = actual.iter().zip(expected).filter(|(a, e)| a != e).count()
        + actual.len().abs_diff(expected.len());
    let max_abs = actual
        .iter()
        .zip(expected)
        .map(|(a, e)| ((*a).into() - (*e).into()).abs())
        .fold(0.0, f64::max);
    Agreement {
        n: expected.len(),
        max_ulp: Some(if differing == 0 { 0 } else { u32::MAX }),
        max_scaled_excess: None,
        differing,
        rel_l2: if differing == 0 { 0.0 } else { f64::INFINITY },
        max_abs,
    }
}

/// One case: a lane of `GROUPS × width` rows, on the host and the device.
struct Case<'a> {
    step: &'a DecoderStep,
    stream: &'a Arc<CudaStream>,
    tolerances: &'a ToleranceFile,
    shape: StepShape,
    seed: u32,
    tok: Vec<i32>,
    pos: Vec<i32>,
    flags: Vec<u32>,
    device: (CudaSlice<i32>, CudaSlice<i32>, CudaSlice<u32>),
}

impl<'a> Case<'a> {
    fn new(
        step: &'a DecoderStep,
        stream: &'a Arc<CudaStream>,
        tolerances: &'a ToleranceFile,
        width: usize,
        seed: u32,
    ) -> Result<Self, LegError> {
        let (shape, pos, flags) = lane_rows(width);
        let rows = shape.rows;
        let tok: Vec<i32> = fp16_uniform(rows * POSITIONS, seed, 1.0)
            .into_iter()
            .map(|u| ((u + 1.0) * 0.5 * (VOCAB - 1) as f32) as i32)
            .collect();
        let device = (
            stream.clone_htod(&tok)?,
            stream.clone_htod(&pos)?,
            stream.clone_htod(&flags)?,
        );
        Ok(Self {
            step,
            stream,
            tolerances,
            shape,
            seed,
            tok,
            pos,
            flags,
            device,
        })
    }

    fn label(&self, what: &str) -> String {
        format!("W = {}, {GROUPS} groups, {what}", self.shape.width)
    }

    fn host(&self) -> reference::StepCall<'_> {
        reference::StepCall {
            rows: reference::RowState {
                tok: &self.tok,
                pos: &self.pos,
                flags: &self.flags,
            },
            shape: self.shape,
            rounding: reference::Rounding::Fp16,
            layer: LAYER,
        }
    }

    /// `wdec_embed`.
    fn embed(&self, out: &mut Vec<LegRow>) -> Result<(), LegError> {
        let (emb, pe) = (
            fp16_uniform(VOCAB * D, self.seed, 2.0),
            fp16_uniform(POSITIONS * D, self.seed + 1, 1.0),
        );
        let mut want = vec![0.0; self.shape.rows * D];
        reference::embed(&self.host(), &emb, &pe, &mut want);
        let (emb_dev, pe_dev) = (upload(self.stream, &emb)?, upload(self.stream, &pe)?);
        let mut x = self.stream.alloc_zeros::<u16>(want.len())?;
        let (tok, pos, flags) = (
            self.device.0.as_view(),
            self.device.1.as_view(),
            self.device.2.as_view(),
        );
        let call = StepCall {
            rows: Rows {
                tok: &tok,
                pos: &pos,
                flags: &flags,
            },
            shape: self.shape,
            layer: LAYER,
        };
        let (tokens, positions) = (emb_dev.as_view(), pe_dev.as_view());
        let table = Embedding {
            tokens: &tokens,
            positions: &positions,
        };
        self.step
            .embed(self.stream, &call, &table, &mut x.as_view_mut())?;
        let got = self.stream.clone_dtoh(&x)?;
        out.push(judge_f16(
            "wdec_embed",
            self.label("embedding"),
            (&got, &want),
            Scale::Plain,
            self.tolerances,
        )?);
        Ok(())
    }

    /// `wdec_kv_write`, then `wdec_self_attn` over the written caches.
    fn self_attention(&self, out: &mut Vec<LegRow>) -> Result<(), LegError> {
        let s = self.shape;
        let SelfInputs {
            mut kc,
            mut vc,
            qkv,
            mut hist,
        } = self_inputs(&s, &self.pos, self.seed);
        let (mut kc_dev, mut vc_dev) = (upload(self.stream, &kc)?, upload(self.stream, &vc)?);
        let mut hist_dev = self.stream.clone_htod(&hist)?;
        let qkv_dev = upload(self.stream, &qkv)?;
        reference::kv_write(
            &self.host(),
            &qkv,
            &mut reference::Cache {
                kc: &mut kc,
                vc: &mut vc,
                hist: &mut hist,
            },
        );
        let (tok, pos, flags) = (
            self.device.0.as_view(),
            self.device.1.as_view(),
            self.device.2.as_view(),
        );
        let call = StepCall {
            rows: Rows {
                tok: &tok,
                pos: &pos,
                flags: &flags,
            },
            shape: s,
            layer: LAYER,
        };
        {
            let (mut k, mut v, mut h) = (
                kc_dev.as_view_mut(),
                vc_dev.as_view_mut(),
                hist_dev.as_view_mut(),
            );
            let mut cache = CacheMut {
                kc: &mut k,
                vc: &mut v,
                hist: &mut h,
                rows: s.lane_rows,
            };
            self.step
                .kv_write(self.stream, &call, &qkv_dev.as_view(), &mut cache)?;
        }
        for (name, device, host) in [("keys", &kc_dev, &kc), ("values", &vc_dev, &vc)] {
            out.push(judge_f16(
                "wdec_kv_write",
                self.label(name),
                (&self.stream.clone_dtoh(device)?, host),
                Scale::Plain,
                self.tolerances,
            )?);
        }
        out.push(judge(
            "wdec_kv_write",
            self.label("history"),
            exact(&self.stream.clone_dtoh(&hist_dev)?, &hist),
            self.tolerances,
        )?);

        let mut want = vec![0.0; s.rows * D];
        let host_cache = reference::CacheRef {
            kc: &kc,
            vc: &vc,
            hist: &hist,
        };
        reference::self_attn(&self.host(), &qkv, &host_cache, &mut want);
        let scale = reference_scale::self_attn(&self.host(), &qkv, &host_cache);
        let mut att = self.stream.alloc_zeros::<u16>(want.len())?;
        let (k, v, h) = (kc_dev.as_view(), vc_dev.as_view(), hist_dev.as_view());
        let cache = Cache {
            kc: &k,
            vc: &v,
            hist: &h,
            rows: s.lane_rows,
        };
        self.step.self_attn(
            self.stream,
            &call,
            (&qkv_dev.as_view(), &cache),
            &mut att.as_view_mut(),
        )?;
        out.push(judge_f16(
            "wdec_self_attn",
            self.label("positions 0 to 447, shared history"),
            (&self.stream.clone_dtoh(&att)?, &want),
            Scale::PerElement(&scale),
            self.tolerances,
        )?);
        Ok(())
    }

    /// The three cross-attention kernels, with capture: the probabilities judge
    /// `wdec_cross_pv` (and the scores they come from), the output `wdec_cross_combine`.
    fn cross(&self, out: &mut Vec<LegRow>) -> Result<(), LegError> {
        let s = self.shape;
        let (layout, xkv, q) = cross_inputs(&s, self.seed);
        let xslot = XSLOT.to_vec();
        let mut aslot = vec![-1i32; LAYERS * s.heads()];
        aslot[LAYER * s.heads() + 3] = 0;
        aslot[LAYER * s.heads() + 17] = 1;
        // W = 5 captures as a lane's decode does, one row per group (stride W: rows 0 and 5,
        // row 1 skipped); the others as an alignment pass does, every row (stride 1: rows 0
        // and 1, row W past the buffer).
        let stride = if s.width == 5 { s.width } else { 1 };
        let align_len = CAPTURE_ROWS * POSITIONS * CAPTURE_HEADS * PITCH;
        let mut align = vec![-1.0f32; align_len];
        let mut want = vec![0.0; s.rows * D];
        reference::cross_attn(
            &self.host(),
            &q,
            &reference::Cross {
                xkv: &xkv,
                layout,
                xslot: &xslot,
            },
            Some(&mut reference::Capture {
                aslot: &aslot,
                rows: CAPTURE_ROWS,
                stride,
                heads: CAPTURE_HEADS,
                pitch: PITCH,
                align: &mut align,
            }),
            &mut want,
        );

        let (xkv_dev, q_dev) = (upload(self.stream, &xkv)?, upload(self.stream, &q)?);
        let (xslot_dev, aslot_dev) = (
            self.stream.clone_htod(&xslot)?,
            self.stream.clone_htod(&aslot)?,
        );
        let mut align_dev = upload(self.stream, &align.iter().map(|_| -1.0).collect::<Vec<_>>())?;
        let mut scratch = CrossScratch::new(self.stream, s.rows, s.heads(), FRAMES)?;
        let mut att = self.stream.alloc_zeros::<u16>(want.len())?;
        let (tok, pos, flags) = (
            self.device.0.as_view(),
            self.device.1.as_view(),
            self.device.2.as_view(),
        );
        let call = StepCall {
            rows: Rows {
                tok: &tok,
                pos: &pos,
                flags: &flags,
            },
            shape: s,
            layer: LAYER,
        };
        let (xkv_view, xslot_view, aslot_view) =
            (xkv_dev.as_view(), xslot_dev.as_view(), aslot_dev.as_view());
        let cross = Cross {
            xkv: &xkv_view,
            layout,
            xslot: &xslot_view,
        };
        {
            let mut align_view = align_dev.as_view_mut();
            let mut capture = Capture {
                aslot: &aslot_view,
                rows: CAPTURE_ROWS,
                stride,
                heads: CAPTURE_HEADS,
                pitch: PITCH,
                align: &mut align_view,
            };
            self.step.cross_attn(
                self.stream,
                &call,
                (&q_dev.as_view(), &cross),
                &mut scratch,
                Some(&mut capture),
                &mut att.as_view_mut(),
            )?;
        }
        out.push(judge_f16(
            "wdec_cross_pv",
            self.label("captured probabilities"),
            (&self.stream.clone_dtoh(&align_dev)?, &align),
            Scale::PerElement(&magnitudes(&align)),
            self.tolerances,
        )?);
        let host_cross = reference::Cross {
            xkv: &xkv,
            layout,
            xslot: &xslot,
        };
        let scale = reference_scale::cross_attn(&self.host(), &q, &host_cross);
        out.push(judge_f16(
            "wdec_cross_combine",
            self.label("output, one K/V read per group, slots [2, 0, 1]"),
            (&self.stream.clone_dtoh(&att)?, &want),
            Scale::PerElement(&scale),
            self.tolerances,
        )?);
        Ok(())
    }

    /// `wdec_advance`.
    fn advance(&self, out: &mut Vec<LegRow>) -> Result<(), LegError> {
        let (mut pos, mut counter) = (self.pos.clone(), 5u32);
        reference::advance(&self.flags, &mut pos, POSITIONS, &mut counter);
        let (mut pos_dev, mut step_dev) = (
            self.stream.clone_htod(&self.pos)?,
            self.stream.clone_htod(&[5u32])?,
        );
        {
            let (mut p, mut c) = (pos_dev.as_view_mut(), step_dev.as_view_mut());
            let mut counters = Counters {
                pos: &mut p,
                step: &mut c,
            };
            self.step.advance(
                self.stream,
                &mut counters,
                &self.device.2.as_view(),
                &self.shape,
            )?;
        }
        let got = self.stream.clone_dtoh(&pos_dev)?;
        out.push(judge(
            "wdec_advance",
            self.label("positions"),
            exact(&got, &pos),
            self.tolerances,
        )?);
        out.push(judge(
            "wdec_advance",
            self.label("step counter"),
            exact(&self.stream.clone_dtoh(&step_dev)?, &[counter]),
            self.tolerances,
        )?);
        Ok(())
    }
}

/// Every `wdec` kernel: the step kernels for `W` ∈ {1, 5, 8}, then the GEMVs.
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let step = DecoderStep::load(runtime)?;
    let stream = runtime.stream();
    let mut out = Vec::new();
    for (seed, width) in CASES {
        let case = Case::new(&step, stream, tolerances, width, seed)?;
        case.embed(&mut out)?;
        case.self_attention(&mut out)?;
        case.cross(&mut out)?;
        case.advance(&mut out)?;
    }
    gemv::rows(&step, stream, tolerances, &mut out)?;
    Ok(out)
}

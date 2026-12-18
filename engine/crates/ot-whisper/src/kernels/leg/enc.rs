//! Kernel-leg cases of the `wenc` and `wgelu` areas, `wenc`'s INT8 passes included.

use std::path::Path;
use std::sync::Arc;

use cudakit::cudarc::driver::CudaStream;

use half::f16;

use super::{LegError, LegRow, fp16_values, judge, judge_f16, upload};
use crate::kernels::WhisperRuntime;
use crate::kernels::enc::{EncoderGlue, Gelu, Im2col, LN_EPS, Norm, Positions, XkvPack};
use crate::kernels::q8::{Dequant, Q8Glue};
use crate::parity::{Scale, ToleranceFile, compare_f16, compare_f32};
use crate::quant;
use crate::reference::enc as reference;
use crate::reference::scale as reference_scale;
use crate::xkv::XkvLayout;

/// Turbo's width, the largest Whisper `d`.
pub const D: usize = 1280;
/// Mel frames of a window.
const FRAMES: usize = 3000;
/// Encoder positions of a window.
pub(crate) const POSITIONS: usize = 1500;

/// `wgelu_erf` over all 65,536 FP16 inputs against PyTorch's table (step 2).
///
/// NaN inputs must give NaN; they are compared by NaN-ness, not bits, since both sides only
/// promise a NaN. Every other input is compared bit for bit under the kernel's tolerance.
///
/// # Errors
///
/// [`LegError::Oracle`] when the table is missing or not 128 KiB; a device error.
pub(crate) fn gelu_rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
    table: &Path,
) -> Result<Vec<LegRow>, LegError> {
    let expected = read_table(table)?;
    let gelu = Gelu::load(runtime)?;
    let stream = runtime.stream();
    let inputs: Vec<u16> = (0..=u16::MAX).collect();
    let mut x = stream.clone_htod(&inputs)?;
    gelu.launch(stream, &mut x.as_view_mut())?;
    let got = stream.clone_dtoh(&x)?;
    let (mut actual, mut oracle, mut nan_mismatches) = (Vec::new(), Vec::new(), 0usize);
    for ((input, ours), theirs) in inputs.iter().zip(&got).zip(&expected) {
        let (ours, theirs) = (f16::from_bits(*ours), f16::from_bits(*theirs));
        if f16::from_bits(*input).is_nan() {
            nan_mismatches += usize::from(!(ours.is_nan() && theirs.is_nan()));
        } else {
            actual.push(ours);
            oracle.push(theirs);
        }
    }
    let mut row = judge(
        "wgelu_erf",
        format!("all 65,536 FP16 inputs against {}", table.display()),
        compare_f16(&actual, &oracle, Scale::Plain)?,
        tolerances,
    )?;
    if nan_mismatches > 0 {
        row.verdict.failures.push(format!(
            "{nan_mismatches} NaN inputs without a NaN on both sides"
        ));
    }
    Ok(vec![row])
}

/// The 65,536-entry FP16 table at `path`.
fn read_table(path: &Path) -> Result<Vec<u16>, LegError> {
    let oracle = |reason: String| LegError::Oracle {
        path: path.to_owned(),
        reason,
    };
    let bytes = std::fs::read(path).map_err(|error| {
        oracle(format!(
            "{error}; write it on a GPU with scripts/bench/wn_oracle/oracle_gelu_table.py --out {}",
            path.parent()
                .map_or_else(String::new, |dir| dir.display().to_string())
        ))
    })?;
    if bytes.len() != 2 * 65_536 {
        return Err(oracle(format!("{} bytes, expected 131072", bytes.len())));
    }
    Ok(bytes
        .chunks_exact(2)
        .map(|pair| u16::from_le_bytes([pair[0], pair[1]]))
        .collect())
}

/// Every `wenc` kernel against [`crate::reference::enc`] on turbo's shapes with two windows.
///
/// # Errors
///
/// A device error.
pub(crate) fn rows(
    runtime: &WhisperRuntime,
    tolerances: &ToleranceFile,
) -> Result<Vec<LegRow>, LegError> {
    let glue = EncoderGlue::load(runtime)?;
    let stream = runtime.stream();
    let mut rows = Vec::new();
    im2col_rows(&glue, stream, tolerances, &mut rows)?;
    elementwise_rows(&glue, stream, tolerances, &mut rows)?;
    norm_rows(&glue, stream, tolerances, &mut rows)?;
    xkv_rows(&glue, stream, tolerances, &mut rows)?;
    q8_rows(&Q8Glue::load(runtime)?, stream, tolerances, &mut rows)?;
    Ok(rows)
}

/// The INT8 passes against [`crate::quant`], bit for bit: the activations of two windows at
/// both encoder input widths, with a row of zeros and a row whose products tie at one half;
/// then the dequantize of INT32 sums as large as an fc2 product's.
fn q8_rows(
    glue: &Q8Glue,
    stream: &Arc<CudaStream>,
    tolerances: &ToleranceFile,
    rows: &mut Vec<LegRow>,
) -> Result<(), LegError> {
    for (cols, seed) in [(D, 11), (4 * D, 12)] {
        let n = 2 * POSITIONS;
        let mut x = fp16_values(n * cols, seed, 6.0, 0.0);
        x[..cols].fill(0.0);
        // absmax 254, so `x · 127 / 254` is 0.5, 1.5, ...: ties to even.
        for (i, v) in x[cols..2 * cols].iter_mut().enumerate() {
            *v = if i == 0 {
                254.0
            } else {
                (2 * (i % 8) + 1) as f32
            };
        }
        let x_dev = upload(stream, &x)?;
        let mut q_dev = stream.alloc_zeros::<i8>(n * cols)?;
        let mut s_dev = stream.alloc_zeros::<f32>(n)?;
        glue.quantize_rows(
            stream,
            &x_dev.as_view(),
            &mut q_dev.as_view_mut(),
            &mut s_dev.as_view_mut(),
        )?;
        let (q_want, s_want) = quant::quantize_rows(&x, cols);
        let flat = |q: &[i8], s: &[f32]| -> Vec<f32> {
            q.iter()
                .map(|v| f32::from(*v))
                .chain(s.iter().copied())
                .collect()
        };
        let got = flat(&stream.clone_dtoh(&q_dev)?, &stream.clone_dtoh(&s_dev)?);
        rows.push(judge(
            "wenc_q8_rows",
            format!("[{n}, {cols}], a zero row and a tie row"),
            compare_f32(&got, &flat(&q_want, &s_want))?,
            tolerances,
        )?);
    }

    let (n, outputs) = (POSITIONS, D);
    let span = 127 * 127 * 5120;
    let acc: Vec<i32> = (0..n * outputs)
        .map(|i| ((i as i64 * 2_654_435_761) % (2 * span + 1) - span) as i32)
        .collect();
    let sx: Vec<f32> = fp16_values(n, 13, 0.05, 0.06);
    let sw: Vec<f32> = fp16_values(outputs, 14, 1e-4, 2e-4);
    let bias = fp16_values(outputs, 15, 1.0, 0.0);
    let (acc_dev, sx_dev, sw_dev) = (
        stream.clone_htod(&acc)?,
        stream.clone_htod(&sx)?,
        stream.clone_htod(&sw)?,
    );
    let b_dev = upload(stream, &bias)?;
    let mut y_dev = stream.alloc_zeros::<u16>(n * outputs)?;
    let out = Dequant {
        sx: &sx_dev.as_view(),
        sw: &sw_dev.as_view(),
        b: &b_dev.as_view(),
    };
    glue.dequantize(stream, &acc_dev.as_view(), out, &mut y_dev.as_view_mut())?;
    let want: Vec<f32> = acc
        .iter()
        .enumerate()
        .map(|(i, a)| {
            let (r, c) = (i / outputs, i % outputs);
            f16::from_bits(quant::dequantize(*a, sx[r], sw[c], bias[c])).to_f32()
        })
        .collect();
    rows.push(judge_f16(
        "wenc_q8_dequant",
        format!("[{n}, {outputs}], sums up to 127² · 5120"),
        (&stream.clone_dtoh(&y_dev)?, &want),
        Scale::Plain,
        tolerances,
    )?);
    Ok(())
}

/// Both convolutions' im2col: copies, so bit-exact.
fn im2col_rows(
    glue: &EncoderGlue,
    stream: &Arc<CudaStream>,
    tolerances: &ToleranceFile,
    rows: &mut Vec<LegRow>,
) -> Result<(), LegError> {
    // conv1 im2col: 2 windows of 128 mels.
    let n_mels = 128;
    let mel = fp16_values(2 * n_mels * FRAMES, 1, 2.0, 0.0);
    let shape = Im2col {
        batch: 2,
        channels: n_mels,
        frames: FRAMES,
    };
    let mel_dev = upload(stream, &mel)?;
    let mut x = stream.alloc_zeros::<u16>(2 * FRAMES * 3 * n_mels)?;
    glue.im2col1(stream, &mel_dev.as_view(), &mut x.as_view_mut(), shape)?;
    let want = reference::im2col1(&mel, n_mels, FRAMES);
    rows.push(judge_f16(
        "wenc_im2col1",
        "2 x [128, 3000]".into(),
        (&stream.clone_dtoh(&x)?, &want),
        Scale::Plain,
        tolerances,
    )?);

    // conv2 im2col: 2 windows of conv1 output at d = 1280.
    let h1 = fp16_values(2 * FRAMES * D, 2, 3.0, 0.0);
    let shape = Im2col {
        batch: 2,
        channels: D,
        frames: FRAMES,
    };
    let h1_dev = upload(stream, &h1)?;
    let mut x = stream.alloc_zeros::<u16>(2 * POSITIONS * 3 * D)?;
    glue.im2col2(stream, &h1_dev.as_view(), &mut x.as_view_mut(), shape)?;
    let want = reference::im2col2(&h1, FRAMES, D);
    rows.push(judge_f16(
        "wenc_im2col2",
        "2 x [3000, 1280]".into(),
        (&stream.clone_dtoh(&x)?, &want),
        Scale::Plain,
        tolerances,
    )?);

    Ok(())
}

/// The positions add and the bias fill.
fn elementwise_rows(
    glue: &EncoderGlue,
    stream: &Arc<CudaStream>,
    tolerances: &ToleranceFile,
    rows: &mut Vec<LegRow>,
) -> Result<(), LegError> {
    // Positions over two windows.
    let mut host = fp16_values(2 * POSITIONS * D, 3, 4.0, 0.0);
    let table = fp16_values(POSITIONS * D, 4, 1.0, 0.0);
    let (mut x, table_dev) = (upload(stream, &host)?, upload(stream, &table)?);
    let positions = Positions {
        table: &table_dev.as_view(),
        d: D,
        period: POSITIONS,
    };
    glue.add_pos(stream, &mut x.as_view_mut(), positions)?;
    reference::add_pos(&mut host, &table, D, POSITIONS);
    rows.push(judge_f16(
        "wenc_add_pos",
        "2 x [1500, 1280]".into(),
        (&stream.clone_dtoh(&x)?, &host),
        Scale::Plain,
        tolerances,
    )?);

    // Bias fill into rows wider than the bias.
    let (ld, n) = (1536, D);
    let mut y = fp16_values(POSITIONS * ld, 9, 1.0, 0.0);
    let bias = fp16_values(n, 10, 1.0, 0.0);
    let (mut y_dev, bias_dev) = (upload(stream, &y)?, upload(stream, &bias)?);
    glue.fill_bias(stream, &mut y_dev.as_view_mut(), &bias_dev.as_view(), ld)?;
    reference::fill_bias(&mut y, ld, &bias);
    rows.push(judge_f16(
        "wenc_fill_bias",
        "[1500, 1536], bias 1280".into(),
        (&stream.clone_dtoh(&y_dev)?, &y),
        Scale::Plain,
        tolerances,
    )?);

    Ok(())
}

/// The layer-norm cases: centred rows, and rows with a mean of 60 against a spread of 8, where
/// a mean held in one FP32 word is coarse beside the values it is subtracted from.
pub const NORM_CASES: [(&str, f32); 2] = [("centred", 0.0), ("offset 60", 60.0)];

/// The layer norms' weight and bias, `[d]` each.
#[must_use]
pub fn norm_weights() -> (Vec<f32>, Vec<f32>) {
    (fp16_values(D, 5, 1.0, 1.0), fp16_values(D, 6, 0.5, 0.0))
}

/// The layer norms' input rows `[1500][d]` around `offset`.
#[must_use]
pub fn norm_input(offset: f32) -> Vec<f32> {
    fp16_values(POSITIONS * D, 7, 8.0, offset)
}

/// The residual `wenc_add_layernorm` adds to [`norm_input`].
#[must_use]
pub fn norm_residual() -> Vec<f32> {
    fp16_values(POSITIONS * D, 8, 2.0, 0.0)
}

/// Both layer norms, centred and offset rows.
fn norm_rows(
    glue: &EncoderGlue,
    stream: &Arc<CudaStream>,
    tolerances: &ToleranceFile,
    rows: &mut Vec<LegRow>,
) -> Result<(), LegError> {
    let (w, b) = norm_weights();
    let (w_dev, b_dev) = (upload(stream, &w)?, upload(stream, &b)?);
    let (w_view, b_view) = (w_dev.as_view(), b_dev.as_view());
    let norm = Norm {
        w: &w_view,
        b: &b_view,
        eps: LN_EPS,
    };
    for (case, offset) in NORM_CASES {
        let x = norm_input(offset);
        let x_dev = upload(stream, &x)?;
        let mut out = stream.alloc_zeros::<u16>(x.len())?;
        glue.layernorm(stream, &x_dev.as_view(), norm, &mut out.as_view_mut())?;
        let want = reference::layernorm(&x, D, &w, &b);
        let scale = reference_scale::layernorm(&x, D, &w, &b);
        rows.push(judge_f16(
            "wenc_layernorm",
            format!("[1500, 1280] {case}"),
            (&stream.clone_dtoh(&out)?, &want),
            Scale::PerElement(&scale),
            tolerances,
        )?);

        let (mut xh, mut dh) = (x.clone(), norm_residual());
        let (mut x_dev, mut d_dev) = (upload(stream, &xh)?, upload(stream, &dh)?);
        glue.add_layernorm(
            stream,
            &mut x_dev.as_view_mut(),
            &mut d_dev.as_view_mut(),
            norm,
        )?;
        // The residual add's terms are the two addends.
        let added: Vec<f64> = (xh.iter().zip(&dh))
            .map(|(a, b)| f64::from(a.abs()) + f64::from(b.abs()))
            .collect();
        reference::add_layernorm(&mut xh, &mut dh, D, (&w, &b));
        rows.push(judge_f16(
            "wenc_add_layernorm",
            format!("[1500, 1280] {case}, residual"),
            (&stream.clone_dtoh(&x_dev)?, &xh),
            Scale::PerElement(&added),
            tolerances,
        )?);
        let scale = reference_scale::layernorm(&xh, D, &w, &b);
        rows.push(judge_f16(
            "wenc_add_layernorm",
            format!("[1500, 1280] {case}, norm"),
            (&stream.clone_dtoh(&d_dev)?, &dh),
            Scale::PerElement(&scale),
            tolerances,
        )?);
    }

    Ok(())
}

/// The cross K/V pack into a slot table.
fn xkv_rows(
    glue: &EncoderGlue,
    stream: &Arc<CudaStream>,
    tolerances: &ToleranceFile,
    rows: &mut Vec<LegRow>,
) -> Result<(), LegError> {
    // Cross K/V pack: turbo's 4 decoder layers and 20 heads, 3 slots, windows to slots 2 and 0.
    let layout = XkvLayout {
        slots: 3,
        layers: 4,
        heads: 20,
        frames: POSITIONS,
        head_dim: 64,
    };
    let gemm = fp16_values(2 * POSITIONS * 2 * D, 11, 2.0, 0.0);
    let mut want = vec![0.0; layout.slots * layout.slot_elements()];
    let slots = [2, 0];
    reference::xkv_pack(&layout, &gemm, &slots, 3, &mut want);
    let (gemm_dev, slots_dev) = (upload(stream, &gemm)?, stream.clone_htod(&slots)?);
    let mut xkv = stream.alloc_zeros::<u16>(want.len())?;
    let slots_view = slots_dev.as_view();
    let pack = XkvPack {
        slots: &slots_view,
        layout,
        layer: 3,
    };
    glue.xkv_pack(stream, &gemm_dev.as_view(), &mut xkv.as_view_mut(), pack)?;
    rows.push(judge_f16(
        "wenc_xkv_pack",
        "turbo, 2 windows to slots [2, 0], layer 3".into(),
        (&stream.clone_dtoh(&xkv)?, &want),
        Scale::Plain,
        tolerances,
    )?);
    Ok(())
}

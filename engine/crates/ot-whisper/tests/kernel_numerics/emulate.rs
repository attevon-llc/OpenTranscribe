//! The kernels' arithmetic in f32 on the host, in the device's order of operations.
//!
//! Each function follows its kernel in `engine/kernels/ot-whisper-kernels/src` line by line:
//! the same per-thread strides, xor-butterfly reductions and fused multiply-adds (the PTX of
//! `wenc` and `wdec` carries `fma.rn.f32` where these call `mul_add`), and FP16 rounding at the
//! same points. `exp` is the correctly rounded f32 exponential, where the device calls libdevice's
//! `expf` (within 2 ulp), so a probability on a rounding boundary may round the other way here.
//! On the K-1 inputs they reproduce the device's figures: the GEMV rows bit for bit, the layer
//! norms and cross attention to the ulp, self attention to within the exponential's flips.

use half::f16;

/// `value` rounded to the nearest FP16, as the kernels store it.
pub(crate) fn r16(value: f32) -> f32 {
    f16::from_f32(value).to_f32()
}

/// The f32 exponential, correctly rounded.
fn exp32(x: f32) -> f32 {
    f64::from(x).exp() as f32
}

/// A warp's xor butterfly: every lane ends with `combine` over the 32 lanes, in the device's
/// pairing (`common::block_reduce`).
fn butterfly(lanes: &mut [f32; 32], combine: impl Fn(f32, f32) -> f32) {
    for offset in [16, 8, 4, 2, 1] {
        let before = *lanes;
        for (i, lane) in lanes.iter_mut().enumerate() {
            *lane = combine(before[i], before[i ^ offset]);
        }
    }
}

/// `common::block_sum` over one value per thread (a multiple of 32 threads): each warp's
/// butterfly, then a butterfly over the warps' partials padded with zeros.
fn block_sum(per_thread: &[f32]) -> f32 {
    let mut partials = [0.0f32; 32];
    for (partial, warp) in partials.iter_mut().zip(per_thread.chunks_exact(32)) {
        let mut lanes = [0.0f32; 32];
        lanes.copy_from_slice(warp);
        butterfly(&mut lanes, |a, b| a + b);
        *partial = lanes[0];
    }
    butterfly(&mut partials, |a, b| a + b);
    partials[0]
}

/// Threads of the layer-norm and attention blocks (`ROW_THREADS`, `ATTN_THREADS`).
const THREADS: usize = 128;

/// Where the layer norm's mean comes from.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Mean {
    /// The kernel's: an FP32 block sum divided by `d`.
    Device,
    /// The f64 mean rounded once to FP32: the best any statistic held in one FP32 word can do,
    /// whatever algorithm computes it (two-pass, Welford as PyTorch's `layer_norm_kernel.cu`).
    ExactlyRounded,
}

/// A small systematic defect planted in [`layernorm`], each one the class must still reject.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum Flaw {
    /// The kernel as it is.
    None,
    /// The unbiased variance, `/ (n - 1)`.
    UnbiasedVariance,
    /// Epsilon `1e-3` instead of `1e-5`.
    Eps1e3,
    /// The final rounding toward zero instead of to nearest.
    TowardZero,
    /// `2^-11` added to every output before its rounding.
    Bias,
    /// FP16 subnormal outputs flushed to zero.
    FlushSubnormals,
}

/// `value` rounded to FP16 the way `flaw` says.
fn store(value: f32, flaw: Flaw) -> f32 {
    let nearest = f16::from_f32(value);
    match flaw {
        Flaw::TowardZero if f64::from(nearest).abs() > f64::from(value).abs() => {
            f16::from_bits(nearest.to_bits() - 1).to_f32()
        }
        Flaw::FlushSubnormals if nearest.to_f32().abs() < 2f32.powi(-14) => 0.0,
        _ => nearest.to_f32(),
    }
}

/// `wenc_layernorm` (`ln_row`): two passes over each row for the mean and the biased variance,
/// `rsqrt`, then `(v - mean) · rstd · w + b` rounded once; `flaw` plants a defect.
pub(crate) fn layernorm(
    x: &[f32],
    d: usize,
    (w, b): (&[f32], &[f32]),
    (mean_from, flaw): (Mean, Flaw),
) -> Vec<f32> {
    let mut out = Vec::with_capacity(x.len());
    for row in x.chunks_exact(d) {
        let pairs = |t: usize| {
            (t..d / 2)
                .step_by(THREADS)
                .map(|i| (row[2 * i], row[2 * i + 1]))
        };
        let sums: Vec<f32> = (0..THREADS)
            .map(|t| pairs(t).fold(0.0, |s, (a, c)| s + (a + c)))
            .collect();
        let mean = match mean_from {
            Mean::Device => block_sum(&sums) / d as f32,
            Mean::ExactlyRounded => {
                (row.iter().map(|v| f64::from(*v)).sum::<f64>() / d as f64) as f32
            }
        };
        let squares: Vec<f32> = (0..THREADS)
            .map(|t| {
                pairs(t).fold(0.0, |s, (a, c)| {
                    let (da, dc) = (a - mean, c - mean);
                    s + da.mul_add(da, dc * dc)
                })
            })
            .collect();
        let n = if flaw == Flaw::UnbiasedVariance {
            d - 1
        } else {
            d
        };
        let variance = block_sum(&squares) / n as f32;
        let eps = if flaw == Flaw::Eps1e3 { 1e-3 } else { 1e-5 };
        let rstd = (1.0 / f64::from(variance + eps).sqrt()) as f32;
        let shift = if flaw == Flaw::Bias {
            2f32.powi(-11)
        } else {
            0.0
        };
        for ((v, w), b) in row.iter().zip(w).zip(b) {
            out.push(store(((v - mean) * rstd).mul_add(*w, *b) + shift, flaw));
        }
    }
    out
}

/// `wdec_self_attn` for one row and head (`wdec/attn.rs`): the query scaled by 1/8 and rounded,
/// one warp's butterfly per score rounded to FP16, the block's softmax with each probability
/// rounded to FP16, and two halves of the block each summing every other position.
pub(crate) fn self_attention(q: &[f32], keys: &[&[f32]], values: &[&[f32]]) -> Vec<f32> {
    let q: Vec<f32> = q.iter().map(|v| r16(v * 0.125)).collect();
    let scores: Vec<f32> = keys
        .iter()
        .map(|k| {
            let mut lanes = [0.0f32; 32];
            for (l, lane) in lanes.iter_mut().enumerate() {
                *lane = q[2 * l].mul_add(k[2 * l], q[2 * l + 1] * k[2 * l + 1]);
            }
            butterfly(&mut lanes, |a, b| a + b);
            r16(lanes[0])
        })
        .collect();
    let m = scores.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let per_thread: Vec<f32> = (0..THREADS)
        .map(|t| {
            scores
                .iter()
                .skip(t)
                .step_by(THREADS)
                .fold(0.0, |s, x| s + exp32(x - m))
        })
        .collect();
    let sum = block_sum(&per_thread);
    let probs: Vec<f32> = scores.iter().map(|x| r16(exp32(x - m) / sum)).collect();
    (0..64)
        .map(|c| {
            let mut halves = [0.0f32; 2];
            for (j, (p, v)) in probs.iter().zip(values).enumerate() {
                halves[j % 2] = p.mul_add(v[c], halves[j % 2]);
            }
            r16(halves[0] + halves[1])
        })
        .collect()
}

/// Frames per chunk of the cross-attention kernels (`CHUNK`).
const CHUNK: usize = 64;

/// One chunk's `(max, Σ exp)` as `wdec_cross_scores` takes it: lane `l` holds frames `l` and
/// `l + 32`, frames past the end are minus infinity.
fn chunk_stat(scores: &[f32]) -> (f32, f32) {
    let at = |i: usize| scores.get(i).copied().unwrap_or(f32::NEG_INFINITY);
    let mut lanes = [0.0f32; 32];
    for (l, lane) in lanes.iter_mut().enumerate() {
        *lane = at(l).max(at(l + 32));
    }
    butterfly(&mut lanes, f32::max);
    let m = lanes[0];
    let term = |x: f32| {
        if x == f32::NEG_INFINITY {
            0.0
        } else {
            exp32(x - m)
        }
    };
    for (l, lane) in lanes.iter_mut().enumerate() {
        *lane = term(at(l)) + term(at(l + 32));
    }
    butterfly(&mut lanes, |a, b| a + b);
    (m, lanes[0])
}

/// `wdec_cross_scores`, `wdec_cross_pv` and `wdec_cross_combine` for one row and head
/// (`wdec/cross.rs`, `wdec/xattn.rs`): FP16 scores, per-chunk statistics merged with fused
/// multiply-adds, FP16 probabilities, each chunk's `P · V` as 16 frame groups summed in order, and
/// the chunks' FP32 partials summed in order before the one rounding. `keys` and `values` are
/// `[frames][64]`.
pub(crate) fn cross_attention(q: &[f32], keys: &[f32], values: &[f32]) -> Vec<f32> {
    let q: Vec<f32> = q.iter().map(|v| r16(v * 0.125)).collect();
    let scores: Vec<f32> = keys
        .chunks_exact(64)
        .map(|k| {
            let dot = (0..32).fold(0.0f32, |a, w| {
                a + q[2 * w].mul_add(k[2 * w], q[2 * w + 1] * k[2 * w + 1])
            });
            r16(dot)
        })
        .collect();
    let stats: Vec<(f32, f32)> = scores.chunks(CHUNK).map(chunk_stat).collect();
    let m = stats.iter().map(|s| s.0).fold(f32::NEG_INFINITY, f32::max);
    let sum = stats
        .iter()
        .fold(0.0f32, |s, (cm, cs)| cs.mul_add(exp32(cm - m), s));
    let probs: Vec<f32> = scores.iter().map(|x| r16(exp32(x - m) / sum)).collect();
    (0..64)
        .map(|c| {
            let total = probs.chunks(CHUNK).enumerate().fold(0.0f32, |t, (k, p)| {
                let part = (0..16).fold(0.0f32, |s, g| {
                    let group = (g..p.len()).step_by(16).fold(0.0f32, |a, jj| {
                        p[jj].mul_add(values[(k * CHUNK + jj) * 64 + c], a)
                    });
                    s + group
                });
                t + part
            });
            r16(total)
        })
        .collect()
}

/// `wdec_gemv_*` (`wdec/gemv.rs`): per output, lane `l` accumulates words `4l..4l + 4` of every
/// 128-word pass with fused multiply-adds, the warp sums the lanes with a butterfly, and the bias
/// is added before the one rounding. `x` is `[rows][k]`, `w` `[outputs][k]`.
pub(crate) fn gemv(x: &[f32], k: usize, w: &[f32], bias: Option<&[f32]>) -> Vec<f32> {
    let mut y = Vec::with_capacity(x.len() / k * (w.len() / k));
    for row in x.chunks_exact(k) {
        for (o, weights) in w.chunks_exact(k).enumerate() {
            let mut lanes = [0.0f32; 32];
            for (l, lane) in lanes.iter_mut().enumerate() {
                *lane = (8 * l..k)
                    .step_by(256)
                    .flat_map(|start| start..start + 8)
                    .fold(0.0, |acc, i| weights[i].mul_add(row[i], acc));
            }
            butterfly(&mut lanes, |a, b| a + b);
            y.push(r16(lanes[0] + bias.map_or(0.0, |b| b[o])));
        }
    }
    y
}

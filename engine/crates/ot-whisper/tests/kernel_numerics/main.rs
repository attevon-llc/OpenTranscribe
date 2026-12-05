//! The kernels' arithmetic, emulated on the host ([`emulate`]), against their references on the
//! K-1 kernel-leg inputs and judged with the committed tolerances, the way the GPU leg judges the
//! device (`src/kernels/leg`).
//!
//! K-1 failed eight rows of the *accumulation order* class on a plain `max_ulp = 2`: the layer
//! norms on rows with a mean of 60 (8 and 7 ulp), decoder self attention at W = 5 and 8 (14 and
//! 222), cross attention (50, 167, 49) and the 5,120-long GEMV (5). The emulations reproduce those
//! figures; each worst element is a value that cancels to near zero, so its error is judged
//! against the magnitude of the terms it sums (`reference::scale`, WN plan section 3.2). The
//! class also bounds the relative L2 error and the share of differing elements, from the K-1
//! measurements, so small systematic defects fail: each planted one below must exceed a limit by
//! at least [`MARGIN`].

mod emulate;

use half::f16;
use ot_whisper::kernels::leg::dec::gemv::{GemvCase, case as gemv_case, cases as gemv_cases};
use ot_whisper::kernels::leg::dec::{
    CASES, FRAMES, LAYER, POSITIONS, XSLOT, cross_inputs, lane_rows, self_inputs,
};
use ot_whisper::kernels::leg::enc::{D, NORM_CASES, norm_input, norm_residual, norm_weights};
use ot_whisper::parity::{Agreement, ParityError, Scale, Tolerance, ToleranceFile, compare_f16};
use ot_whisper::reference::dec::{self as rdec, HEAD_DIM};
use ot_whisper::reference::enc as renc;
use ot_whisper::reference::scale;
use ot_whisper::xkv::Half;

use emulate::{Flaw, Mean};

/// How far past its tightest-crossed limit a planted defect must land.
const MARGIN: f64 = 2.0;

fn tolerance(kernel: &str) -> Result<Tolerance, ParityError> {
    ToleranceFile::load(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/kernel_tolerances.toml"),
    )?
    .tolerance_for(kernel)
}

fn compare(got: &[f32], want: &[f32], scale: &[f64]) -> Result<Agreement, ParityError> {
    let halves = |v: &[f32]| v.iter().map(|x| f16::from_f32(*x)).collect::<Vec<_>>();
    compare_f16(&halves(got), &halves(want), Scale::PerElement(scale))
}

/// The largest measured-to-limit ratio over the limits `kernel` sets: below 1 passes.
fn worst_ratio(kernel: &str, a: &Agreement) -> Result<f64, ParityError> {
    let t = tolerance(kernel)?;
    let ratio = |got: f64, limit: Option<f64>| match limit {
        Some(0.0) if got > 0.0 => f64::INFINITY,
        Some(limit) if limit > 0.0 => got / limit,
        _ => 0.0,
    };
    let ulp = |v: Option<u32>| v.map_or(f64::INFINITY, f64::from);
    Ok([
        ratio(ulp(a.max_ulp), t.max_ulp.map(f64::from)),
        ratio(a.differing_fraction(), t.max_differing_fraction),
        ratio(a.rel_l2, t.max_rel_l2),
        ratio(a.max_abs, t.max_abs),
        ratio(
            a.max_scaled_excess.unwrap_or(f64::INFINITY),
            t.max_scaled_excess,
        ),
    ]
    .into_iter()
    .fold(0.0, f64::max))
}

/// `agreement` passes `kernel`'s committed tolerance.
fn passes(kernel: &str, agreement: &Agreement) -> Result<(), ParityError> {
    let failures = tolerance(kernel)?.check(agreement).failures;
    assert!(failures.is_empty(), "{kernel}: {failures:?} {agreement:?}");
    Ok(())
}

/// `agreement` fails `kernel`'s committed tolerance by at least [`MARGIN`].
fn fails_by_margin(kernel: &str, agreement: &Agreement, what: &str) -> Result<(), ParityError> {
    let ratio = worst_ratio(kernel, agreement)?;
    eprintln!("{what}: {ratio:.1} times the limit; {agreement:?}");
    assert!(
        ratio >= MARGIN,
        "{what} passes {kernel} or fails by only {ratio:.2}"
    );
    Ok(())
}

/// The layer-norm case at `offset` (after the residual add when `residual`) with weights `w`:
/// the emulation with `flaw` against the reference.
fn layer_norm(
    offset: f32,
    residual: bool,
    w: &[f32],
    (mean, flaw): (Mean, Flaw),
) -> Result<Agreement, ParityError> {
    let b = norm_weights().1;
    let mut x = norm_input(offset);
    if residual {
        let mut dx = norm_residual();
        renc::add_layernorm(&mut x, &mut dx, D, (w, &b));
    }
    let want = renc::layernorm(&x, D, w, &b);
    let got = emulate::layernorm(&x, D, (w, &b), (mean, flaw));
    compare(&got, &want, &scale::layernorm(&x, D, w, &b))
}

#[test]
fn layer_norms_pass() -> Result<(), ParityError> {
    let w = norm_weights().0;
    for (case, offset) in NORM_CASES {
        for (kernel, residual) in [("wenc_layernorm", false), ("wenc_add_layernorm", true)] {
            let a = layer_norm(offset, residual, &w, (Mean::Device, Flaw::None))?;
            eprintln!("{kernel} {case}: {a:?}");
            passes(kernel, &a)?;
        }
    }
    Ok(())
}

/// The offset rows' near-zero ulps are the FP32 mean's: the f64 mean rounded once to FP32, which
/// no FP32 statistic (two-pass, Welford) improves on, loses exactly what the kernel's mean does.
#[test]
fn the_offset_rows_lose_what_any_fp32_mean_loses() -> Result<(), ParityError> {
    let (w, offset) = (norm_weights().0, NORM_CASES[1].1);
    let device = layer_norm(offset, false, &w, (Mean::Device, Flaw::None))?;
    let best = layer_norm(offset, false, &w, (Mean::ExactlyRounded, Flaw::None))?;
    assert_eq!(device.max_ulp, best.max_ulp);
    assert!(device.max_ulp > Some(2), "K-1 measured 8: {device:?}");
    Ok(())
}

const FLAWS: [Flaw; 5] = [
    Flaw::UnbiasedVariance,
    Flaw::Eps1e3,
    Flaw::TowardZero,
    Flaw::Bias,
    Flaw::FlushSubnormals,
];

#[test]
fn small_systematic_layer_norm_defects_fail() -> Result<(), ParityError> {
    let w = norm_weights().0;
    for flaw in FLAWS {
        let a = layer_norm(NORM_CASES[1].1, false, &w, (Mean::Device, flaw))?;
        fails_by_margin("wenc_layernorm", &a, &format!("{flaw:?}"))?;
    }
    // A packing slip: the weights of each FP16 pair swapped.
    let swapped: Vec<f32> = w.chunks_exact(2).flat_map(|p| [p[1], p[0]]).collect();
    let b = norm_weights().1;
    let x = norm_input(NORM_CASES[1].1);
    let got = emulate::layernorm(&x, D, (&swapped, &b), (Mean::Device, Flaw::None));
    let a = compare(
        &got,
        &renc::layernorm(&x, D, &w, &b),
        &scale::layernorm(&x, D, &w, &b),
    )?;
    fails_by_margin("wenc_layernorm", &a, "swapped weights")
}

/// One channel with weight 300, as real activations have: the scale is per element, so the
/// outlier does not loosen the check of the other channels.
#[test]
fn an_outlier_channel_does_not_loosen_its_neighbours() -> Result<(), ParityError> {
    let mut w = norm_weights().0;
    w[7] = 300.0;
    let offset = NORM_CASES[1].1;
    passes(
        "wenc_layernorm",
        &layer_norm(offset, false, &w, (Mean::Device, Flaw::None))?,
    )?;
    for flaw in [Flaw::FlushSubnormals, Flaw::Bias] {
        let a = layer_norm(offset, false, &w, (Mean::Device, flaw))?;
        fails_by_margin("wenc_layernorm", &a, &format!("outlier channel, {flaw:?}"))?;
    }
    Ok(())
}

/// How the self-attention emulation reads the cache.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Read {
    /// As the kernel: position `j` from the slot of row `hist[r][j]`.
    Kernel,
    /// A planted defect: every position from the row's own slot, ignoring the history table.
    OwnSlot,
    /// A planted defect: position 0 left out.
    SkipFirst,
}

/// The self-attention case of `(seed, width)`: the reference and the emulation reading as `read`.
fn self_case(seed: u32, width: usize, read: Read) -> Result<Agreement, ParityError> {
    let (s, pos, flags) = lane_rows(width);
    let tok = vec![0; s.rows * POSITIONS];
    let mut inputs = self_inputs(&s, &pos, seed);
    let call = rdec::StepCall {
        rows: rdec::RowState {
            tok: &tok,
            pos: &pos,
            flags: &flags,
        },
        shape: s,
        rounding: rdec::Rounding::Fp16,
        layer: LAYER,
    };
    let mut cache = rdec::Cache {
        kc: &mut inputs.kc,
        vc: &mut inputs.vc,
        hist: &mut inputs.hist,
    };
    rdec::kv_write(&call, &inputs.qkv, &mut cache);
    let (kc, vc, hist) = (&inputs.kc, &inputs.vc, &inputs.hist);
    let mut want = vec![0.0; s.rows * D];
    let cache = rdec::CacheRef { kc, vc, hist };
    rdec::self_attn(&call, &inputs.qkv, &cache, &mut want);
    let mut got = want.clone();
    for r in 0..s.rows {
        let Some(p) = rdec::live(&call.rows, &s, r) else {
            continue;
        };
        let first = usize::from(read == Read::SkipFirst && p > 0);
        for head in 0..s.heads() {
            let at = |j: usize| {
                let holder = if read == Read::OwnSlot {
                    r
                } else {
                    hist[r * POSITIONS + j] as usize
                };
                s.cache_slot(LAYER, holder, j) + head * HEAD_DIM
            };
            let keys: Vec<&[f32]> = (first..=p).map(|j| &kc[at(j)..at(j) + HEAD_DIM]).collect();
            let values: Vec<&[f32]> = (first..=p).map(|j| &vc[at(j)..at(j) + HEAD_DIM]).collect();
            let q = &inputs.qkv[r * 3 * D + head * HEAD_DIM..][..HEAD_DIM];
            got[r * D + head * HEAD_DIM..][..HEAD_DIM]
                .copy_from_slice(&emulate::self_attention(q, &keys, &values));
        }
    }
    compare(&got, &want, &scale::self_attn(&call, &inputs.qkv, &cache))
}

#[test]
fn decoder_self_attention_passes() -> Result<(), ParityError> {
    for (seed, width) in CASES {
        let agreement = self_case(seed, width, Read::Kernel)?;
        eprintln!("W = {width}: {agreement:?}");
        passes("wdec_self_attn", &agreement)?;
    }
    // K-1's 14 ulp at W = 5, reproduced: a value of -3.96e-3 off by one FP16 step of the
    // probabilities that sum to it.
    assert_eq!(
        self_case(CASES[1].0, CASES[1].1, Read::Kernel)?.max_ulp,
        Some(14)
    );
    Ok(())
}

#[test]
fn planted_self_attention_indexing_defects_fail() -> Result<(), ParityError> {
    for (read, what) in [
        (Read::OwnSlot, "history ignored"),
        (Read::SkipFirst, "position 0 skipped"),
    ] {
        let agreement = self_case(CASES[1].0, CASES[1].1, read)?;
        fails_by_margin("wdec_self_attn", &agreement, what)?;
    }
    Ok(())
}

/// The cross-attention case of `(seed, width)`, the emulation reading the window's first
/// `frames` frames from the slot `slot_of` picks for a group.
fn cross_case(
    (seed, width): (u32, usize),
    frames: usize,
    slot_of: impl Fn(usize) -> usize,
) -> Result<Agreement, ParityError> {
    let (s, pos, flags) = lane_rows(width);
    let tok = vec![0; s.rows * POSITIONS];
    let (layout, xkv, q) = cross_inputs(&s, seed);
    let call = rdec::StepCall {
        rows: rdec::RowState {
            tok: &tok,
            pos: &pos,
            flags: &flags,
        },
        shape: s,
        rounding: rdec::Rounding::Fp16,
        layer: LAYER,
    };
    let mut want = vec![0.0; s.rows * D];
    let cross = rdec::Cross {
        xkv: &xkv,
        layout,
        xslot: &XSLOT,
    };
    rdec::cross_attn(&call, &q, &cross, None, &mut want);
    let mut got = want.clone();
    for r in (0..s.rows).filter(|r| rdec::live(&call.rows, &s, *r).is_some()) {
        let slot = slot_of(r / width);
        for head in 0..s.heads() {
            let block = |half| &xkv[layout.head_block(slot, LAYER, half, head)..][..frames * 64];
            let q = &q[r * D + head * HEAD_DIM..][..HEAD_DIM];
            let o = emulate::cross_attention(q, block(Half::K), block(Half::V));
            got[r * D + head * HEAD_DIM..][..HEAD_DIM].copy_from_slice(&o);
        }
    }
    compare(&got, &want, &scale::cross_attn(&call, &q, &cross))
}

fn kernel_slot(group: usize) -> usize {
    XSLOT[group] as usize
}

#[test]
fn decoder_cross_attention_passes() -> Result<(), ParityError> {
    let mut raw = Vec::new();
    for case in CASES {
        let agreement = cross_case(case, FRAMES, kernel_slot)?;
        eprintln!("W = {}: {agreement:?}", case.1);
        passes("wdec_cross_combine", &agreement)?;
        raw.push(agreement.max_ulp);
    }
    // K-1 measured 50, 167 and 49 on the device.
    assert_eq!(raw, [Some(50), Some(167), Some(49)]);
    Ok(())
}

#[test]
fn planted_cross_attention_defects_fail() -> Result<(), ParityError> {
    let tail = cross_case(CASES[0], FRAMES - FRAMES % 64, kernel_slot)?;
    fails_by_margin("wdec_cross_combine", &tail, "last partial chunk dropped")?;
    let slot = cross_case(CASES[0], FRAMES, |group| group)?;
    fails_by_margin(
        "wdec_cross_combine",
        &slot,
        "group index taken for the slot",
    )
}

/// The GEMV case of `rows` rows, with input `drop` left out of every output when given.
fn gemv_agreement(rows: usize, seed: u32, drop: Option<usize>) -> Result<Agreement, ParityError> {
    let GemvCase {
        outputs: _,
        inputs,
        has_bias,
        x,
        mut w,
        bias,
    } = gemv_case(rows, seed);
    let bias = has_bias.then_some(bias.as_slice());
    let want = rdec::gemv(&x, inputs, &w, bias);
    let scale = scale::gemv(&x, inputs, &w, bias);
    if let Some(i) = drop {
        for row in w.chunks_exact_mut(inputs) {
            row[i] = 0.0;
        }
    }
    compare(&emulate::gemv(&x, inputs, &w, bias), &want, &scale)
}

fn gemv_kernel(rows: usize) -> &'static str {
    ["wdec_gemv_1", "wdec_gemv_2", "wdec_gemv_4", "wdec_gemv_8"]
        [rows.next_power_of_two().trailing_zeros() as usize]
}

#[test]
fn gemvs_pass() -> Result<(), ParityError> {
    for (rows, seed) in gemv_cases() {
        let agreement = gemv_agreement(rows, seed, None)?;
        eprintln!("{rows} rows: {agreement:?}");
        passes(gemv_kernel(rows), &agreement)?;
        if rows == 2 {
            // K-1's row, bit for bit: 5 ulp on 4.59e-5, an output whose terms sum to about 64.
            assert_eq!((agreement.max_ulp, agreement.differing), (Some(5), 4));
        }
    }
    Ok(())
}

/// One small term dropped from every output: the input at the first percentile of `|x|` in the
/// first row, whose products with the weights (±0.05) are below 1e-3 against outputs near 1.
#[test]
fn a_dropped_small_gemv_term_fails() -> Result<(), ParityError> {
    let (rows, seed) = gemv_cases().nth(1).unwrap_or_default();
    let GemvCase { inputs, x, .. } = gemv_case(rows, seed);
    let mut order: Vec<usize> = (0..inputs).collect();
    order.sort_by(|a, b| x[*a].abs().total_cmp(&x[*b].abs()));
    let small = order[inputs / 100];
    eprintln!("dropped input {small}: |x| = {}", x[small].abs());
    let agreement = gemv_agreement(rows, seed, Some(small))?;
    fails_by_margin(gemv_kernel(rows), &agreement, "one small term dropped")
}

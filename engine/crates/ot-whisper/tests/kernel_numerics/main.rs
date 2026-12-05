//! The kernels' arithmetic, emulated on the host ([`emulate`]), against their references on the
//! K-1 kernel-leg inputs and judged with the committed tolerances, the way the GPU leg judges
//! the device (`src/kernels/leg`).
//!
//! K-1 failed eight rows of the *accumulation order* class on a plain `max_ulp = 2`: the layer
//! norms on rows with a mean of 60 (8 and 7 ulp), decoder self attention at W = 5 and 8 (14 and
//! 222), cross attention (50, 167, 49) and the 5,120-long GEMV (5). The emulations reproduce
//! those figures, and every one sits on a value far below its neighbours: a sum that cancels to
//! near zero keeps the absolute error of the terms it summed. Counted at the scale of its group
//! (WN plan section 3.2), each is at most one FP16 step; the planted defects below are not.

mod emulate;

use half::f16;
use ot_whisper::kernels::leg::dec::gemv::{GemvCase, case as gemv_case, cases as gemv_cases};
use ot_whisper::kernels::leg::dec::{
    CASES, FRAMES, LAYER, POSITIONS, XSLOT, cross_inputs, lane_rows, self_inputs,
};
use ot_whisper::kernels::leg::enc::{D, NORM_CASES, norm_input, norm_residual, norm_weights};
use ot_whisper::parity::{Agreement, ParityError, ToleranceFile, compare_f16_grouped};
use ot_whisper::reference::dec::{self as rdec, HEAD_DIM};
use ot_whisper::reference::enc as renc;
use ot_whisper::xkv::Half;

use emulate::Mean;

fn tolerances() -> Result<ToleranceFile, ParityError> {
    ToleranceFile::load(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/kernel_tolerances.toml"),
    )
}

fn compare(got: &[f32], want: &[f32], group: usize) -> Result<Agreement, ParityError> {
    let halves = |v: &[f32]| v.iter().map(|x| f16::from_f32(*x)).collect::<Vec<_>>();
    compare_f16_grouped(&halves(got), &halves(want), group)
}

/// `agreement` judged with `kernel`'s committed tolerance: `Ok` when it passes.
fn verdict(kernel: &str, agreement: &Agreement) -> Result<Vec<String>, ParityError> {
    Ok(tolerances()?
        .tolerance_for(kernel)?
        .check(agreement)
        .failures)
}

#[test]
fn layer_norms_on_offset_rows_are_one_step_at_scale() -> Result<(), ParityError> {
    let (w, b) = norm_weights();
    for (case, offset) in NORM_CASES {
        let x = norm_input(offset);
        let want = renc::layernorm(&x, D, &w, &b);
        let ln = compare(&emulate::layernorm(&x, D, (&w, &b), Mean::Device), &want, D)?;
        let (mut xh, mut dh) = (x, norm_residual());
        renc::add_layernorm(&mut xh, &mut dh, D, (&w, &b));
        let add = compare(&emulate::layernorm(&xh, D, (&w, &b), Mean::Device), &dh, D)?;
        eprintln!("{case}: layernorm {ln:?}\n{case}: add_layernorm {add:?}");
        assert_eq!(
            verdict("wenc_layernorm", &ln)?,
            Vec::<String>::new(),
            "{case}"
        );
        assert_eq!(
            verdict("wenc_add_layernorm", &add)?,
            Vec::<String>::new(),
            "{case}"
        );
        assert_eq!(
            (ln.max_ulp_at_scale, add.max_ulp_at_scale),
            (Some(1), Some(1))
        );
    }
    Ok(())
}

/// The offset rows' near-zero ulps are the FP32 mean's: the f64 mean rounded once to FP32, which
/// no FP32 statistic (two-pass, Welford) improves on, loses exactly what the kernel's mean does.
#[test]
fn the_offset_rows_lose_what_any_fp32_mean_loses() -> Result<(), ParityError> {
    let (w, b) = norm_weights();
    let x = norm_input(NORM_CASES[1].1);
    let want = renc::layernorm(&x, D, &w, &b);
    let device = compare(&emulate::layernorm(&x, D, (&w, &b), Mean::Device), &want, D)?;
    let best = compare(
        &emulate::layernorm(&x, D, (&w, &b), Mean::ExactlyRounded),
        &want,
        D,
    )?;
    assert_eq!(device.max_ulp, best.max_ulp);
    assert!(device.max_ulp > Some(2), "K-1 measured 8: {device:?}");
    Ok(())
}

#[test]
fn a_planted_layer_norm_defect_fails_at_scale() -> Result<(), ParityError> {
    // The weights of each FP16 pair swapped, a packing slip.
    let (w, b) = norm_weights();
    let swapped: Vec<f32> = w.chunks_exact(2).flat_map(|p| [p[1], p[0]]).collect();
    let x = norm_input(NORM_CASES[1].1);
    let want = renc::layernorm(&x, D, &w, &b);
    let got = compare(
        &emulate::layernorm(&x, D, (&swapped, &b), Mean::Device),
        &want,
        D,
    )?;
    assert!(!verdict("wenc_layernorm", &got)?.is_empty(), "{got:?}");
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
    compare(&got, &want, HEAD_DIM)
}

#[test]
fn decoder_self_attention_is_one_step_at_scale() -> Result<(), ParityError> {
    for (seed, width) in CASES {
        let agreement = self_case(seed, width, Read::Kernel)?;
        eprintln!("W = {width}: {agreement:?}");
        assert_eq!(
            verdict("wdec_self_attn", &agreement)?,
            Vec::<String>::new(),
            "W = {width}"
        );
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
fn planted_self_attention_indexing_defects_fail_at_scale() -> Result<(), ParityError> {
    for read in [Read::OwnSlot, Read::SkipFirst] {
        let agreement = self_case(CASES[1].0, CASES[1].1, read)?;
        assert!(
            !verdict("wdec_self_attn", &agreement)?.is_empty(),
            "{agreement:?}"
        );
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
    compare(&got, &want, HEAD_DIM)
}

fn kernel_slot(group: usize) -> usize {
    XSLOT[group] as usize
}

#[test]
fn decoder_cross_attention_is_one_step_at_scale() -> Result<(), ParityError> {
    let mut raw = Vec::new();
    for case in CASES {
        let agreement = cross_case(case, FRAMES, kernel_slot)?;
        eprintln!("W = {}: {agreement:?}", case.1);
        assert_eq!(
            verdict("wdec_cross_combine", &agreement)?,
            Vec::<String>::new()
        );
        raw.push(agreement.max_ulp);
    }
    // K-1 measured 50, 167 and 49 on the device.
    assert_eq!(raw, [Some(50), Some(167), Some(49)]);
    Ok(())
}

#[test]
fn planted_cross_attention_defects_fail_at_scale() -> Result<(), ParityError> {
    // The window's last, partial chunk not read; and the group index taken for its slot.
    let tail = cross_case(CASES[0], FRAMES - FRAMES % 64, kernel_slot)?;
    let slot = cross_case(CASES[0], FRAMES, |group| group)?;
    for agreement in [tail, slot] {
        assert!(
            !verdict("wdec_cross_combine", &agreement)?.is_empty(),
            "{agreement:?}"
        );
    }
    Ok(())
}

fn gemv_agreement(rows: usize, seed: u32, plant: bool) -> Result<Agreement, ParityError> {
    let GemvCase {
        outputs,
        inputs,
        has_bias,
        x,
        mut w,
        bias,
    } = gemv_case(rows, seed);
    let bias = has_bias.then_some(bias.as_slice());
    let want = rdec::gemv(&x, inputs, &w, bias);
    if plant {
        // The reduction's last input left out, a loop bound off by one.
        for row in w.chunks_exact_mut(inputs) {
            row[inputs - 1] = 0.0;
        }
    }
    compare(&emulate::gemv(&x, inputs, &w, bias), &want, outputs)
}

#[test]
fn gemvs_are_one_step_at_scale() -> Result<(), ParityError> {
    for (rows, seed) in gemv_cases() {
        let agreement = gemv_agreement(rows, seed, false)?;
        let kernel = ["wdec_gemv_1", "wdec_gemv_2", "wdec_gemv_4", "wdec_gemv_8"]
            [rows.next_power_of_two().trailing_zeros() as usize];
        assert_eq!(
            verdict(kernel, &agreement)?,
            Vec::<String>::new(),
            "{rows} rows"
        );
        if rows == 2 {
            // K-1's row, bit for bit: 5 ulp on 4.59e-5, an output whose terms sum to about 64.
            assert_eq!((agreement.max_ulp, agreement.differing), (Some(5), 4));
        }
    }
    Ok(())
}

#[test]
fn a_planted_gemv_defect_fails_at_scale() -> Result<(), ParityError> {
    let (rows, seed) = gemv_cases().nth(1).unwrap_or_default();
    let agreement = gemv_agreement(rows, seed, true)?;
    assert!(
        !verdict("wdec_gemv_2", &agreement)?.is_empty(),
        "{agreement:?}"
    );
    Ok(())
}

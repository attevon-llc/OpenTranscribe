//! Planted defects against the committed tolerances: each
//! kernel's arithmetic is emulated on the host in the kernel's order and precision, once as
//! written (it must pass its tolerance against the reference) and once with a defect a kernel
//! could plausibly carry (it must fail by at least [`MARGIN`] times the tightest limit it
//! crosses), as `ot-whisper/tests/kernel_numerics` does for the Whisper kernels. This keeps the
//! limits the E-1 leg will set from being loose enough to pass a real bug.

#![expect(
    clippy::unwrap_used,
    reason = "test helpers: a missing tolerance must fail the test"
)]

mod attn;
#[path = "../../../../kernels/ot-nn-kernels/src/blocked.rs"]
#[expect(
    unreachable_pub,
    reason = "the kernel crate's own source file, included by #[path] so the host emulations run \
              the device's sum order; its `pub` items are that crate's and `cargo xtask kernels \
              check` pins its text"
)]
mod blocked;
mod conv;
mod fp32;
mod lstm;
mod lstm_head;
mod pool;
mod relattn;
mod span;

use half::f16;
use ot_whisper::parity::{Agreement, Scale, Tolerance, ToleranceFile, compare_f16, compare_f32};

/// How far past its tightest-crossed limit a planted defect must land.
const MARGIN: f64 = 2.0;

fn tolerance(kernel: &str) -> Tolerance {
    ToleranceFile::load(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/kernel_tolerances.toml"),
    )
    .unwrap()
    .tolerance_for(kernel)
    .unwrap()
}

/// FP16 comparison of FP32 values holding FP16 results.
fn compare_halves(got: &[f32], want: &[f32], scale: Scale<'_>) -> Agreement {
    let halves = |v: &[f32]| v.iter().map(|x| f16::from_f32(*x)).collect::<Vec<_>>();
    compare_f16(&halves(got), &halves(want), scale).unwrap()
}

/// FP32 comparison.
fn compare_fp32(got: &[f32], want: &[f32]) -> Agreement {
    compare_f32(got, want).unwrap()
}

/// The largest measured-to-limit ratio over the limits `kernel` sets: below 1 passes.
fn worst_ratio(kernel: &str, a: &Agreement) -> f64 {
    let t = tolerance(kernel);
    let ratio = |got: f64, limit: Option<f64>| match limit {
        Some(0.0) if got > 0.0 => f64::INFINITY,
        Some(limit) if limit > 0.0 => got / limit,
        _ => 0.0,
    };
    let ulp = |v: Option<u32>| v.map_or(0.0, f64::from);
    [
        ratio(ulp(a.max_ulp), t.max_ulp.map(f64::from)),
        ratio(a.differing_fraction(), t.max_differing_fraction),
        ratio(a.rel_l2, t.max_rel_l2),
        ratio(a.max_abs, t.max_abs),
        ratio(a.max_scaled_excess.unwrap_or(0.0), t.max_scaled_excess),
    ]
    .into_iter()
    .fold(0.0, f64::max)
}

/// `agreement` passes `kernel`'s committed tolerance.
fn passes(kernel: &str, agreement: &Agreement) {
    let ratio = worst_ratio(kernel, agreement);
    eprintln!("{kernel}, as written: {ratio:.2} of the limit; {agreement:?}");
    let failures = tolerance(kernel).check(agreement).failures;
    assert!(failures.is_empty(), "{kernel}: {failures:?} {agreement:?}");
}

/// `agreement` fails `kernel`'s committed tolerance by at least [`MARGIN`].
fn fails_by_margin(kernel: &str, agreement: &Agreement, what: &str) {
    let ratio = worst_ratio(kernel, agreement);
    eprintln!("{kernel}, {what}: {ratio:.1} times the limit; {agreement:?}");
    assert!(
        ratio >= MARGIN,
        "{kernel}: the planted defect `{what}` is only {ratio:.2} times the limit; {agreement:?}"
    );
}

/// Deterministic FP16 values in about `[offset - scale, offset + scale)`.
fn values(len: usize, seed: u32, scale: f32, offset: f32) -> Vec<f32> {
    ot_whisper::kernels::leg::fp16_values(len, seed, scale, offset)
}

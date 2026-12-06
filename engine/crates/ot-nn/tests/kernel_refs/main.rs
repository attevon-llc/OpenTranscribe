//! Each `nn` host reference against PyTorch CPU on the same inputs, judged with its kernel's
//! tolerance class (`tests/kernel_tolerances.toml`). The fixtures are written by
//! `scripts/encoder_oracle/kernel_refs.py` (CPU only, the backend venv, plan section 7.0 rule 4)
//! into `tests/fixtures/kernel_refs/`.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "test helpers: a missing or malformed fixture must fail the test"
)]

mod fixtures;

mod attn;
mod conv;
mod embed;
mod head;
mod lstm;
mod pool;
mod relattn;

use half::f16;
use ot_whisper::parity::{Agreement, Scale, ToleranceFile, compare_f16, compare_f32};

/// The committed tolerance file.
fn tolerances() -> ToleranceFile {
    ToleranceFile::load(
        &std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/kernel_tolerances.toml"),
    )
    .unwrap()
}

/// FP16 values as `f16`.
fn halves(values: &[f32]) -> Vec<f16> {
    values.iter().map(|v| f16::from_f32(*v)).collect()
}

/// Asserts `agreement` is inside `kernel`'s tolerance.
fn assert_inside(kernel: &str, case: &str, agreement: &Agreement) {
    let verdict = tolerances().tolerance_for(kernel).unwrap().check(agreement);
    eprintln!("{kernel} [{case}]: {agreement:?}");
    assert!(
        verdict.is_ok(),
        "{kernel} [{case}]: {:?} {agreement:?}",
        verdict.failures
    );
}

/// The FP16 reference against PyTorch's FP32 output rounded to FP16, each element scaled.
fn check_f16(kernel: &str, case: &str, reference: &[f32], torch: &[f32], scale: Scale<'_>) {
    let agreement = compare_f16(&halves(reference), &halves(torch), scale).unwrap();
    assert_inside(kernel, case, &agreement);
}

/// The FP32 reference against PyTorch's FP32 output.
fn check_f32(kernel: &str, case: &str, reference: &[f32], torch: &[f32]) {
    let agreement = compare_f32(reference, torch).unwrap();
    assert_inside(kernel, case, &agreement);
}

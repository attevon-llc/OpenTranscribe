//! The ulp at scale (WN plan section 3.2): an element below its group's RMS is counted in FP16
//! steps at that RMS, every other element exactly as the plain ulp distance, and the
//! *accumulation order* class judges it while the *exact* class keeps the plain distance.

use half::f16;
use ot_whisper::parity::{
    ParityError, ToleranceFile, compare_f16, compare_f16_grouped, ulp_distance_at_scale,
    ulp_distance_f16,
};

const TOLERANCES: &str = include_str!("kernel_tolerances.toml");

fn halves(values: &[f32]) -> Vec<f16> {
    values.iter().map(|v| f16::from_f32(*v)).collect()
}

fn h(value: f32) -> f16 {
    f16::from_f32(value)
}

fn class(name: &str) -> Result<ot_whisper::parity::Tolerance, ParityError> {
    Ok(*ToleranceFile::parse(TOLERANCES)?.class(name)?)
}

#[test]
fn at_or_above_the_scale_it_is_the_plain_distance() {
    let (one, next) = (h(1.0), f16::from_bits(h(1.0).to_bits() + 3));
    assert_eq!(ulp_distance_at_scale(next, one, 0.5), 3);
    assert_eq!(
        ulp_distance_at_scale(next, one, 1.0),
        ulp_distance_f16(next, one)
    );
    // No scale, or a non-finite one, is no floor.
    for scale in [0.0, -1.0, f64::NAN, f64::INFINITY] {
        assert_eq!(ulp_distance_at_scale(next, one, scale), 3);
    }
}

#[test]
fn below_the_scale_it_counts_steps_of_the_scale() {
    // 6.0e-5 and 5.4e-5 are about 100 FP16 steps apart; at a scale of 0.07 (steps of 2^-14)
    // they are 0.1 of a step: one, rounded up.
    let (want, got) = (h(6.0e-5), h(5.4e-5));
    assert!(ulp_distance_f16(got, want) > 90);
    assert_eq!(ulp_distance_at_scale(got, want, 0.07), 1);
    // Three steps of the scale stay three steps.
    let step = 2f32.powi(-14);
    assert_eq!(
        ulp_distance_at_scale(h(1e-4 + 3.0 * step), h(1e-4), 0.07),
        3
    );
    // Equal values and NaNs are what the plain distance says.
    assert_eq!(ulp_distance_at_scale(want, want, 0.07), 0);
    assert_eq!(ulp_distance_at_scale(f16::NAN, want, 0.07), u32::MAX);
}

#[test]
fn each_group_is_counted_at_its_own_rms() -> Result<(), ParityError> {
    // Group 1 is near zero throughout: its RMS is its own scale, so its 3-step error stays 3.
    let want = halves(&[1.0, -1.0, 1e-4, 1.0, 1e-4, 1e-4, 1e-4, 1e-4]);
    let mut got = want.clone();
    got[2] = h(1e-4 + 2e-5);
    got[5] = f16::from_bits(want[5].to_bits() + 3);
    let grouped = compare_f16_grouped(&got, &want, 4)?;
    assert_eq!(grouped.max_ulp_at_scale, Some(3));
    let whole = compare_f16(&got, &want)?;
    assert_eq!(
        whole.max_ulp_at_scale,
        Some(1),
        "one group: all at RMS ~0.6"
    );
    assert!(whole.max_ulp > Some(100));
    Ok(())
}

#[test]
fn accumulation_order_judges_at_scale_and_exact_stays_plain() -> Result<(), ParityError> {
    let want = halves(&[0.5, -0.25, 6.0e-5, 1.0]);
    let mut near_zero = want.clone();
    near_zero[2] = h(5.4e-5);
    let agreement = compare_f16_grouped(&near_zero, &want, 4)?;
    assert!(class("accumulation_order")?.check(&agreement).is_ok());
    assert!(!class("exact")?.check(&agreement).is_ok());
    assert!(!class("one_rounding")?.check(&agreement).is_ok());

    let mut three = want.clone();
    three[3] = f16::from_bits(want[3].to_bits() + 3);
    let verdict = class("accumulation_order")?.check(&compare_f16_grouped(&three, &want, 4)?);
    assert_eq!(verdict.failures, ["max_ulp_at_scale: 3 > 2"]);
    Ok(())
}

#[test]
fn the_ulp_at_scale_cannot_judge_f32_data() -> Result<(), ParityError> {
    let agreement = ot_whisper::parity::compare_f32(&[1.0], &[1.0])?;
    let verdict = class("accumulation_order")?.check(&agreement);
    assert_eq!(verdict.failures, ["max_ulp_at_scale: the data is not FP16"]);
    Ok(())
}

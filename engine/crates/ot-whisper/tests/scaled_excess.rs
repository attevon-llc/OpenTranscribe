//! The scaled excess (WN plan section 3.2): an element's error beyond one FP16 step, over the
//! magnitude of the terms it sums; the *accumulation order* class bounds it beside the relative
//! L2 error and the share of differing elements, and a kernel of the class may add a plain
//! `max_ulp`.

use half::f16;
use ot_whisper::parity::{
    ParityError, Scale, Tolerance, ToleranceFile, compare_f16, compare_f32, scaled_excess,
};

const TOLERANCES: &str = include_str!("kernel_tolerances.toml");

fn halves(values: &[f32]) -> Vec<f16> {
    values.iter().map(|v| f16::from_f32(*v)).collect()
}

fn h(value: f32) -> f16 {
    f16::from_f32(value)
}

fn class(name: &str) -> Result<Tolerance, ParityError> {
    Ok(*ToleranceFile::parse(TOLERANCES)?.class(name)?)
}

#[test]
fn one_step_is_free_and_the_rest_is_over_the_scale() {
    let one = h(1.0);
    let up = |steps: u16| f16::from_bits(one.to_bits() + steps);
    assert_eq!(scaled_excess(one, one, 4.0), 0.0);
    // One step of 1.0 (2^-10) is the final rounding's own flip.
    assert_eq!(scaled_excess(up(1), one, 4.0), 0.0);
    // Three steps: two beyond the free one, over a scale of 4.
    assert_eq!(scaled_excess(up(3), one, 4.0), 2.0 * 2f64.powi(-10) / 4.0);
}

#[test]
fn a_near_zero_value_is_judged_against_its_terms() {
    // 5.4e-5 against 6.0e-5 is about 100 FP16 steps of the value, but 6e-6 over terms of 1.
    let excess = scaled_excess(h(5.4e-5), h(6.0e-5), 1.0);
    assert!(excess > 5e-6 && excess < 7e-6, "{excess}");
    // A leak onto an exactly zero expected value with nothing to scale it fails any limit.
    assert_eq!(scaled_excess(h(3e-6), h(0.0), 0.0), f64::INFINITY);
    assert_eq!(scaled_excess(f16::NAN, h(1.0), 1.0), f64::INFINITY);
}

#[test]
fn compare_takes_the_scale_only_when_given() -> Result<(), ParityError> {
    let want = halves(&[0.5, 6.0e-5]);
    let got = halves(&[0.5, 5.4e-5]);
    assert_eq!(
        compare_f16(&got, &want, Scale::Plain)?.max_scaled_excess,
        None
    );
    let scaled = compare_f16(&got, &want, Scale::PerElement(&[1.0, 1.0]))?;
    assert!(scaled.max_scaled_excess.is_some_and(|e| e < 1e-5));
    assert!(matches!(
        compare_f16(&got, &want, Scale::PerElement(&[1.0])),
        Err(ParityError::LengthMismatch { .. })
    ));
    Ok(())
}

#[test]
fn the_class_needs_a_scale_and_bounds_all_three_figures() -> Result<(), ParityError> {
    let accumulation = class("accumulation_order")?;
    let want = halves(&[0.5, -0.25, 6.0e-5, 1.0]);
    let mut near_zero = want.clone();
    near_zero[2] = h(5.4e-5);
    let terms = [1.0; 4];
    let plain = compare_f16(&want, &want, Scale::Plain)?;
    assert_eq!(
        accumulation.check(&plain).failures,
        ["max_scaled_excess: no per-element scale was given"]
    );
    let f32_data = compare_f32(&[1.0], &[1.0])?;
    assert!(!accumulation.check(&f32_data).is_ok());
    // 6e-6 over terms of 1 is inside γ = 9e-5, but one element of four differing is not inside
    // the class's 3.6%.
    let scaled = compare_f16(&near_zero, &want, Scale::PerElement(&terms))?;
    let failures = accumulation.check(&scaled).failures;
    assert!(
        failures
            .iter()
            .any(|f| f.starts_with("max_differing_fraction"))
    );
    assert!(!failures.iter().any(|f| f.starts_with("max_scaled_excess")));
    Ok(())
}

#[test]
fn a_kernel_may_add_a_plain_ulp_limit_to_the_class() -> Result<(), ParityError> {
    let file = ToleranceFile::parse(&format!(
        "{TOLERANCES}\n[kernels.k]\nclass = \"accumulation_order\"\nmax_ulp = 2\n"
    ))?;
    let k = file.tolerance_for("k")?;
    assert_eq!((k.max_ulp, k.max_scaled_excess), (Some(2), Some(9e-5)));
    // The committed softmax kernels do: a probability has no cancellation to excuse.
    for kernel in ["wdec_cross_pv", "walign_post", "wsearch_token_prob"] {
        assert_eq!(
            ToleranceFile::parse(TOLERANCES)?
                .tolerance_for(kernel)?
                .max_ulp,
            Some(2),
            "{kernel}"
        );
    }
    Ok(())
}

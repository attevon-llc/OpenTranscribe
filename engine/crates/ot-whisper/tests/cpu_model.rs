//! The CPU backend (`ot_whisper::cpu`, lane CPU-W) against the FP32 host reference and
//! `transformers` on the synthetic Whisper (O-synth-T): the parity rule of
//! `docs/design/v080_cpu_whisper_plan.md` section 5.

#[expect(
    dead_code,
    reason = "the shared synthetic-model helpers of every test binary; this one needs the \
              loader and the inputs"
)]
mod common;

use std::num::NonZeroUsize;

use common::{Loaded, TestResult, features, fixtures, loaded};
use ot_whisper::cpu::CpuModel;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;

/// The CPU path against the reference: its products accumulate in `f32` where the reference
/// accumulates in `f64`, and GELU and softmax are `f32`. Measured 2026-12-06 (section 6 of the
/// plan); a layout or arithmetic error gives order one.
const CPU_REL_L2: f64 = 1e-5;

/// The reference's own bound against `transformers` (`tests/host_model.rs`).
const STAGE_REL_L2: f64 = 2e-4;

fn cpu(threads: usize) -> TestResult<CpuModel> {
    let Loaded { model, .. } = loaded()?;
    let threads = NonZeroUsize::new(threads).ok_or("zero threads")?;
    Ok(CpuModel::with_threads(model.clone(), threads)?)
}

fn within(name: &str, ours: &[f32], want: &[f32], bound: f64) -> TestResult {
    let agreement = compare_f32(ours, want)?;
    eprintln!(
        "{name:>24}: rel_l2 {:.3e}, max_abs {:.3e}",
        agreement.rel_l2, agreement.max_abs
    );
    if agreement.rel_l2 > bound {
        return Err(format!("{name}: relative L2 {:.3e} > {bound:e}", agreement.rel_l2).into());
    }
    Ok(())
}

#[test]
fn the_encoder_output_matches_the_reference_and_transformers() -> TestResult {
    let Loaded { model, .. } = loaded()?;
    let cpu = cpu(2)?;
    let oracle = MappedSafetensors::open(&fixtures().join("transformers/activations.safetensors"))?;
    for input in 2..=4 {
        let feats = features(input)?;
        let ours = cpu.encode(&feats)?;
        within(
            &format!("enc_out {input} vs host"),
            &ours,
            &model.encode(&feats, None)?,
            CPU_REL_L2,
        )?;
        let (_, want) = oracle.f32(&format!("enc_out_input{input}"))?;
        within(
            &format!("enc_out {input} vs transformers"),
            &ours,
            &want,
            STAGE_REL_L2,
        )?;
    }
    Ok(())
}

#[test]
fn the_cross_kv_gives_the_reference_step_its_logits() -> TestResult {
    let Loaded { model, .. } = loaded()?;
    let cpu = cpu(2)?;
    let enc_out = model.encode(&features(1)?, None)?;
    let (ours, want) = (cpu.cross_kv(&enc_out)?, model.cross_kv(&enc_out));
    let (mut a, mut b) = (model.new_cache(), model.new_cache());
    for token in [50, 7, 300, 1999] {
        let got = model.step(&mut a, &ours, token)?;
        let expected = model.step(&mut b, &want, token)?;
        within(
            "logits over cpu xkv",
            &got.logits,
            &expected.logits,
            CPU_REL_L2,
        )?;
    }
    Ok(())
}

#[test]
fn the_encoder_output_is_the_same_bits_at_any_thread_count() -> TestResult {
    let feats = features(5)?;
    let one = cpu(1)?.encode(&feats)?;
    for threads in [2, 4] {
        let many = cpu(threads)?.encode(&feats)?;
        assert!(
            one.iter()
                .zip(&many)
                .all(|(a, b)| a.to_bits() == b.to_bits()),
            "the encoder output changed at {threads} threads"
        );
    }
    Ok(())
}

//! The FP32 host reference against `transformers` 5.10.4 and sentence-transformers 5.7.0 FP32
//! on seven seeded tiny models (`scripts/encoder_oracle/tiny_bert.py`), layer by layer.
//!
//! The models are exported in FP32 by the real exporter, so these tests check the layout (fused
//! QKV, head renames) as well as the arithmetic. Every layer's output and the embedding must
//! agree to a relative L2 of [`REL_L2`] (plan section 11.3), the embedding also row by row by
//! cosine; logits and scores, a handful of values each, to [`LOGIT_ABS`], the brief's logit
//! bound (a relative L2 over three logits is one relative error, and PyTorch's own FP32
//! accumulation reaches 1.0e-6 of it on `bert-ce` while every layer stays under 5e-7).

mod common;

use common::{TINY, TestResult, export_tiny, options, tiny_batch, tiny_dir};
use ot_encoder::Output;
use ot_encoder::export::{describe_encoder, export_encoder};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::parity::row_cosines;
use ot_encoder::reference::Stages;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::runner::{Programs, footprint};
use ot_encoder::weights::TensorSource;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;

/// The brief's bound; the stages measure 6e-8 to 6.4e-7 (2026-12-05). A layout or arithmetic
/// error gives order one: a post-LN applied before the residual measured 0.91 to 1.06 at layer 0,
/// RoBERTa positions without the `pad + 1` offset 0.64 to 0.74 at the embeddings.
const REL_L2: f64 = 1e-6;
/// Logits and scores: absolute difference.
const LOGIT_ABS: f64 = 1e-5;

fn check(model: &str, stage: &str, ours: &[f32], want: &[f32]) -> TestResult {
    let agreement = compare_f32(ours, want)?;
    eprintln!(
        "{model:>15} {stage:>9}: rel_l2 {:.3e}, max_abs {:.3e}",
        agreement.rel_l2, agreement.max_abs
    );
    if agreement.rel_l2 > REL_L2 {
        return Err(format!(
            "{model} {stage}: relative L2 {:.3e} > {REL_L2:e}",
            agreement.rel_l2
        )
        .into());
    }
    Ok(())
}

fn check_abs(model: &str, what: &str, ours: &[f32], want: &[f32]) -> TestResult {
    let agreement = compare_f32(ours, want)?;
    eprintln!("{model:>15} {what:>9}: max_abs {:.3e}", agreement.max_abs);
    if agreement.max_abs > LOGIT_ABS {
        return Err(format!(
            "{model} {what}: max |Δ| {:.3e} > {LOGIT_ABS:e}",
            agreement.max_abs
        )
        .into());
    }
    Ok(())
}

fn check_model(name: &str) -> TestResult {
    let exported = export_tiny(name)?;
    let host = HostEncoder::new(&exported)?;
    let batch = tiny_batch(name)?;
    let oracle = MappedSafetensors::open(&tiny_dir(name).join("oracle/activations.safetensors"))?;
    let mut stages = Stages::new();
    let output = host.run_with_stages(&batch, Some(&mut stages))?;
    assert_eq!(
        stages.len(),
        exported.manifest().dims.num_layers + 1,
        "{name}: one stage per layer plus the embeddings"
    );
    for (stage, ours) in &stages {
        check(name, stage, ours, &oracle.f32(stage)?.1)?;
    }
    match output {
        Output::Scores { logits, scores, .. } => {
            check_abs(name, "logits", &logits, &oracle.f32("logits")?.1)?;
            if name == "bert-ce" {
                // A cross-encoder scores as `CrossEncoder.predict` does, here with the
                // checkpoint's `Identity`: the raw logit, not the pipeline's sigmoid that the
                // oracle's `scores` holds for one label.
                check_abs(name, "predict", &scores, &oracle.f32("predict")?.1)?;
            } else {
                check_abs(name, "scores", &scores, &oracle.f32("scores")?.1)?;
            }
        }
        Output::Tokens { .. } => return Err(format!("{name}: no tiny BERT is a backbone").into()),
        Output::Frames { .. } => return Err(format!("{name}: no tiny BERT has a CTC head").into()),
        Output::Embeddings { dim, values } => {
            let want = oracle.f32("embedding")?.1;
            check(name, "embedding", &values, &want)?;
            for (r, cosine) in row_cosines(&values, &want, dim)?.into_iter().enumerate() {
                assert!(cosine >= 0.999_999_9, "{name} row {r}: cosine {cosine}");
            }
        }
    }
    Ok(())
}

#[test]
fn bert_classifier_matches_transformers_at_every_layer() -> TestResult {
    check_model("bert-cls")
}

#[test]
fn bert_cross_encoder_matches_cross_encoder_predict() -> TestResult {
    check_model("bert-ce")
}

#[test]
fn bert_mean_pooled_embedding_matches_sentence_transformers() -> TestResult {
    check_model("bert-st")
}

#[test]
fn xlm_roberta_classifier_matches_transformers_at_every_layer() -> TestResult {
    check_model("roberta-cls")
}

#[test]
fn roberta_cls_pooled_embedding_matches_sentence_transformers() -> TestResult {
    check_model("roberta-st")
}

#[test]
fn distilbert_classifier_matches_transformers_at_every_layer() -> TestResult {
    check_model("distilbert-cls")
}

#[test]
fn distilbert_dense_tanh_embedding_matches_sentence_transformers() -> TestResult {
    check_model("distilbert-st")
}

#[test]
fn fixtures_match_their_manifest() -> TestResult {
    use sha2::{Digest, Sha256};
    let root = tiny_dir("");
    let listing = std::fs::read_to_string(root.join("MANIFEST.sha256"))?;
    let mut seen = std::collections::BTreeSet::new();
    for line in listing.lines() {
        let (sha, path) = line.split_once("  ").ok_or("malformed manifest line")?;
        let got = Sha256::digest(std::fs::read(root.join(path))?);
        let got: String = got.iter().map(|b| format!("{b:02x}")).collect();
        assert_eq!(
            got, sha,
            "{path} differs from MANIFEST.sha256; regenerate with tiny_bert.py"
        );
        seen.insert(path.split('/').next().unwrap_or_default().to_string());
    }
    for name in TINY {
        assert!(seen.contains(name), "{name} is not in MANIFEST.sha256");
    }
    Ok(())
}

// `describe_encoder` and `runner::footprint`: what the engine leases before a model loads must
// be what the export and the device upload then hold (two bytes per value, four for the tensors
// the heads keep in FP32: `DeviceWeights::upload`'s rule).

#[test]
fn the_description_is_the_exported_manifest_without_tensors() -> TestResult {
    for name in TINY {
        let opts = options(name, WeightDtype::F16);
        let described = describe_encoder(&tiny_dir(name), &opts)?;
        let mut exported = export_encoder(&tiny_dir(name), &opts)?.manifest().clone();
        assert!(
            !exported.tensors.is_empty(),
            "{name}: the export has tensors"
        );
        assert!(described.tensors.is_empty(), "{name}: no tensors described");
        exported.tensors.clear();
        assert_eq!(described, exported, "{name}");
    }
    Ok(())
}

#[test]
fn the_footprint_counts_every_uploaded_tensor_at_its_device_width() -> TestResult {
    for name in TINY {
        let exported = export_encoder(&tiny_dir(name), &options(name, WeightDtype::F16))?;
        let manifest = exported.manifest();
        let fp = footprint(manifest)?;
        let mut programs = Programs::new(manifest)?;
        let keep_f32 = programs.f32_weights()?;
        let want: u64 = manifest
            .tensors
            .iter()
            .map(|(n, t)| {
                let width = if keep_f32.contains(n) { 4 } else { 2 };
                t.shape.iter().product::<usize>() as u64 * width
            })
            .sum();
        assert_eq!(fp.weights_bytes, want, "{name}");
        assert_eq!(fp.arena, programs.arena_sizes()?, "{name}");
        assert!(fp.arena.bytes() > 0, "{name}");
    }
    Ok(())
}

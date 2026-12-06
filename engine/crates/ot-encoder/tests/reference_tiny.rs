//! The FP32 host reference against `transformers` 5.10.4 and sentence-transformers 5.7.0 FP32
//! on seven seeded tiny models (`scripts/encoder_oracle/tiny_bert.py`), layer by layer.
//!
//! The models are exported in FP32 by the real exporter, so these tests check the layout (fused
//! QKV, family renames) as well as the arithmetic. Every layer's output must agree to a relative
//! L2 of [`REL_L2`] (plan section 11.3).

mod common;

use common::{TINY, TestResult, export_tiny, tiny_batch, tiny_dir};
use ot_encoder::reference::Stages;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::weights::TensorSource;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;

/// The brief's bound; the stages measure 6e-8 to 6.4e-7 (2026-12-05). A layout or arithmetic
/// error gives order one: a post-LN applied before the residual measured 0.91 to 1.06 at layer 0,
/// RoBERTa positions without the `pad + 1` offset 0.64 to 0.74 at the embeddings.
const REL_L2: f64 = 1e-6;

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

fn check_model(name: &str) -> TestResult {
    let exported = export_tiny(name)?;
    let host = HostEncoder::new(&exported)?;
    let batch = tiny_batch(name)?;
    let oracle = MappedSafetensors::open(&tiny_dir(name).join("oracle/activations.safetensors"))?;
    let mut stages = Stages::new();
    host.hidden(&batch, Some(&mut stages))?;
    assert_eq!(
        stages.len(),
        exported.manifest().dims.num_layers + 1,
        "{name}: one stage per layer plus the embeddings"
    );
    for (stage, ours) in &stages {
        check(name, stage, ours, &oracle.f32(stage)?.1)?;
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

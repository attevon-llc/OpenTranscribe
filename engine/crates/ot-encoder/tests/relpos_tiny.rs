//! The FP32 host reference of MPNet and DeBERTa-v2 against `transformers` 5.10.4 and
//! sentence-transformers 5.7.0 FP32, layer by layer, on the seeded tiny models of
//! `scripts/encoder_oracle/relpos_refs.py tiny`.
//!
//! - `mpnet-st`: an MPNet in a SentenceTransformer (mean pooling, Normalize), rows up to 40
//!   tokens, so the relative bias reaches its logarithmic buckets.
//! - `deberta-gliner`: a DeBERTa-v2 with GLiNER-PII's attention settings (shared keys, p2c and
//!   c2p, 8 log buckets, `norm_rel_ebd`, no absolute positions), stored in GLiNER's snapshot
//!   layout, so the backbone exporter is exercised too.
//!
//! Every stage must agree to a relative L2 of [`REL_L2`] (plan section 11.3), as the BERT
//! family's (`tests/reference_tiny.rs`).

mod common;

use common::{RELPOS, TINY, TestResult, export_tiny, tiny_batch, tiny_dir};
use ot_encoder::Output;
use ot_encoder::config::{Family, Relative};
use ot_encoder::head::Head;
use ot_encoder::parity::row_cosines;
use ot_encoder::reference::Stages;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::runner::valid_tokens;
use ot_encoder::weights::TensorSource;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;

/// The brief's bound (plan section 11.3).
const REL_L2: f64 = 1e-6;

fn check(model: &str, stage: &str, ours: &[f32], want: &[f32]) -> TestResult {
    let a = compare_f32(ours, want)?;
    eprintln!(
        "{model:>15} {stage:>9}: rel_l2 {:.3e}, max_abs {:.3e}",
        a.rel_l2, a.max_abs
    );
    if a.rel_l2 > REL_L2 {
        return Err(format!("{model} {stage}: relative L2 {:.3e} > {REL_L2:e}", a.rel_l2).into());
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
    let d = exported.manifest().dims.hidden_size;
    assert_eq!(stages.len(), exported.manifest().dims.num_layers + 1);
    for (stage, ours) in &stages {
        // Compared at the valid tokens: a padded position's state is not part of the contract
        // (DeBERTa's padded queries attend everywhere, MPNet's are never read).
        let pick = |v: &[f32]| valid_tokens(v, batch.seq(), batch.lengths(), d);
        check(name, stage, &pick(ours), &pick(&oracle.f32(stage)?.1))?;
    }
    match output {
        Output::Embeddings { dim, values } => {
            let want = oracle.f32("embedding")?.1;
            check(name, "embedding", &values, &want)?;
            for (r, c) in row_cosines(&values, &want, dim)?.into_iter().enumerate() {
                assert!(c >= 0.999_999_9, "{name} row {r}: cosine {c}");
            }
        }
        Output::Tokens { values, .. } => {
            let want = valid_tokens(&oracle.f32("hidden")?.1, batch.seq(), batch.lengths(), d);
            check(name, "hidden", &values, &want)?;
        }
        Output::Scores { .. } => return Err(format!("{name}: a classifier").into()),
    }
    Ok(())
}

#[test]
fn mpnet_matches_transformers_at_every_layer_and_sentence_transformers_at_the_end() -> TestResult {
    let exported = export_tiny("mpnet-st")?;
    let m = exported.manifest();
    assert_eq!(m.family, Family::Mpnet);
    assert_eq!(m.relative, Some(Relative::MPNET));
    // The position table loses `padding_idx + 1` rows, as RoBERTa's.
    assert_eq!(m.max_seq_length, 64 - 2);
    check_model("mpnet-st")
}

#[test]
fn the_gliner_backbone_matches_deberta_v2_at_every_layer() -> TestResult {
    let exported = export_tiny("deberta-gliner")?;
    let m = exported.manifest();
    assert_eq!(m.family, Family::DebertaV2);
    assert_eq!(m.head, Head::Tokens);
    assert_eq!(
        m.relative,
        Some(Relative::Disentangled {
            position_buckets: 8,
            max_relative_positions: 64,
        })
    );
    // No absolute position table, and GLiNER's own tensors stay out of the backbone.
    assert!(!m.tensors.contains_key("emb.pos"));
    assert!(m.tensors.keys().all(|k| !k.contains("lstm")));
    check_model("deberta-gliner")
}

#[test]
fn relpos_fixtures_match_their_manifest() -> TestResult {
    use sha2::{Digest, Sha256};
    let root = tiny_dir(RELPOS[0])
        .parent()
        .ok_or("no fixture root")?
        .to_path_buf();
    let listing = std::fs::read_to_string(root.join("MANIFEST.sha256"))?;
    let mut seen = std::collections::BTreeSet::new();
    for line in listing.lines() {
        let (sha, path) = line.split_once("  ").ok_or("malformed manifest line")?;
        let got: String = Sha256::digest(std::fs::read(root.join(path))?)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect();
        assert_eq!(got, sha, "{path}: regenerate with relpos_refs.py tiny");
        seen.insert(path.split('/').next().unwrap_or_default().to_string());
    }
    for name in RELPOS {
        assert!(seen.contains(name), "{name} is not in MANIFEST.sha256");
        // `tiny_dir` picks the fixture set by name.
        assert!(
            !TINY.contains(&name),
            "{name} is also a tiny BERT-family model"
        );
    }
    Ok(())
}

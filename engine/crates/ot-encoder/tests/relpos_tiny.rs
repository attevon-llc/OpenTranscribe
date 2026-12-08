//! The FP32 host reference of MPNet and DeBERTa-v2 against `transformers` 5.10.4 and
//! sentence-transformers 5.7.0 FP32, layer by layer, on the seeded tiny models of
//! `scripts/encoder_oracle/relpos_refs.py tiny`.
//!
//! - `mpnet-st`: an MPNet in a SentenceTransformer (mean pooling, Normalize), rows up to 40
//!   tokens, so the relative bias reaches its logarithmic buckets.
//! - `deberta-gliner`: a DeBERTa-v2 with GLiNER-PII's attention settings (shared keys, p2c and
//!   c2p, 8 log buckets, `norm_rel_ebd`, no absolute positions), stored in GLiNER's snapshot
//!   layout, so the GLiNER exporter is exercised too (its span head: `tests/relpos_tiny.rs`).
//!
//! Every stage must agree to a relative L2 of [`REL_L2`] (plan section 11.3), as the BERT
//! family's (`tests/reference_tiny.rs`); the native CPU backend (RF-E6) runs the same checks at
//! [`CPU_REL_L2`].
//!
//! GLiNER's span model on the host ([`HostSpan`]) is checked against gliner 0.2.30's own
//! `UniEncoderSpanModel.forward` FP32 on the same tiny GLiNER (`deberta-gliner/oracle/span.*`):
//! prompt-and-words rows with words of one, several and no sub-tokens, one to three labels,
//! spans up to `max_width` 4. Every valid span's probability must agree to [`SPAN_MAX_ABS`];
//! the logits PyTorch computes for spans past the text are the decoder's to drop.

mod common;

use std::sync::Arc;

use common::{RELPOS, TINY, TestResult, export_tiny, tiny_batch, tiny_dir};
use ot_encoder::Output;
use ot_encoder::config::{Family, Relative};
use ot_encoder::cpu::{Compute, Cpu};
use ot_encoder::head::Head;
use ot_encoder::parity::row_cosines;
use ot_encoder::reference::Stages;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::reference::gliner::HostSpan;
use ot_encoder::runner::valid_tokens;
use ot_encoder::span::{SpanBackend, SpanBatch};
use ot_encoder::weights::TensorSource;
use ot_whisper::parity::compare_f32;
use ot_whisper::st::MappedSafetensors;
use serde::Deserialize;

/// The brief's bound (plan section 11.3).
const REL_L2: f64 = 1e-6;
/// The CPU backend's: `f32` accumulation (see `tests/reference_tiny.rs`).
const CPU_REL_L2: f64 = 1e-5;

/// The reference (`None`) or the CPU backend.
type Run<'a> = Option<&'a Cpu>;

fn check(model: &str, run: Run<'_>, stage: &str, (ours, want): (&[f32], &[f32])) -> TestResult {
    let a = compare_f32(ours, want)?;
    let bound = if run.is_some() { CPU_REL_L2 } else { REL_L2 };
    eprintln!(
        "{model:>15} {} {stage:>9}: rel_l2 {:.3e}, max_abs {:.3e}",
        if run.is_some() { "cpu" } else { "ref" },
        a.rel_l2,
        a.max_abs
    );
    if a.rel_l2 > bound {
        return Err(format!("{model} {stage}: relative L2 {:.3e} > {bound:e}", a.rel_l2).into());
    }
    Ok(())
}

/// `name` on the reference and on the CPU backend (a pool of three threads).
fn check_model(name: &str) -> TestResult {
    let cpu = Cpu::new(Arc::new(Compute::new(3)?));
    check_run(name, None)?;
    check_run(name, Some(&cpu))
}

fn check_run(name: &str, run: Run<'_>) -> TestResult {
    let exported = export_tiny(name)?;
    let host = match run {
        Some(cpu) => cpu.encoder(&exported)?,
        None => HostEncoder::new(&exported)?,
    };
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
        check(
            name,
            run,
            stage,
            (&pick(ours), &pick(&oracle.f32(stage)?.1)),
        )?;
    }
    match output {
        Output::Embeddings { dim, values } => {
            let want = oracle.f32("embedding")?.1;
            check(name, run, "embedding", (&values, &want))?;
            for (r, c) in row_cosines(&values, &want, dim)?.into_iter().enumerate() {
                assert!(c >= 0.999_999_9, "{name} row {r}: cosine {c}");
            }
        }
        Output::Tokens { values, .. } => {
            let want = valid_tokens(&oracle.f32("hidden")?.1, batch.seq(), batch.lengths(), d);
            check(name, run, "hidden", (&values, &want))?;
        }
        Output::Scores { .. } => return Err(format!("{name}: a classifier").into()),
        Output::Frames { .. } => return Err(format!("{name}: a CTC head").into()),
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
    assert_eq!(
        m.head,
        Head::Span {
            max_width: 4,
            class_token: 5,
        }
    );
    assert_eq!(
        m.relative,
        Some(Relative::Disentangled {
            position_buckets: 8,
            max_relative_positions: 64,
        })
    );
    // No absolute position table; GLiNER's own tensors are the span head's (`tests/relpos_tiny.rs`).
    assert!(!m.tensors.contains_key("emb.pos"));
    // Rows past the backbone's 64 positions are accepted, up to gliner's own limit.
    assert_eq!(m.token_limit(), ot_encoder::export::GLINER_MAX_TOKENS);
    let long = ot_encoder::TokenBatch::from_rows(&[vec![5; 100]], None, m.dims.pad_token_id)?;
    long.check(m)?;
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

/// Twice the largest difference measured (6.1e-6: `f64` sums here, `f32` in PyTorch). The CPU
/// backend, which sums in `f32` as PyTorch does, is held to the same bound.
const SPAN_MAX_ABS: f32 = 1.2e-5;

#[derive(Deserialize)]
struct SpanRow {
    ids: Vec<u32>,
    words: Vec<Option<usize>>,
}

#[derive(Deserialize)]
struct SpanOracle {
    rows: Vec<SpanRow>,
    max_width: usize,
}

fn sigmoid(x: f32) -> f32 {
    1.0 / (1.0 + (-x).exp())
}

#[test]
fn the_span_model_matches_gliner_on_the_tiny_model() -> TestResult {
    let cpu = Cpu::new(Arc::new(Compute::new(3)?));
    span_matches_gliner(None)?;
    span_matches_gliner(Some(&cpu))
}

fn span_matches_gliner(run: Run<'_>) -> TestResult {
    let dir = tiny_dir("deberta-gliner").join("oracle");
    let oracle: SpanOracle =
        serde_json::from_str(&std::fs::read_to_string(dir.join("span.json"))?)?;
    let logits = MappedSafetensors::open(&dir.join("span.safetensors"))?
        .f32("logits")?
        .1;
    let exported = export_tiny("deberta-gliner")?;
    let host = match run {
        Some(cpu) => cpu.span(&exported)?,
        None => HostSpan::new(&exported)?,
    };
    let rows = oracle
        .rows
        .iter()
        .map(|r| (r.ids.clone(), r.words.clone()))
        .collect();
    // All rows in one padded batch: each row must still get what it got alone.
    let got = host.scores(&SpanBatch::new(rows, 0)?)?;
    let mut at = 0;
    let mut worst = 0.0f32;
    for (r, (scores, row)) in got.iter().zip(&oracle.rows).enumerate() {
        let (n, k, c) = (row.words.len(), oracle.max_width, scores.classes);
        assert_eq!((scores.words, scores.max_width), (n, k), "row {r}");
        let want = logits.get(at..at + n * k * c).ok_or("oracle too short")?;
        at += n * k * c;
        for s in 0..n {
            for w in 0..k.min(n - s) {
                for class in 0..c {
                    let i = (s * k + w) * c + class;
                    let d = (scores.probs[i] - sigmoid(want[i])).abs();
                    worst = worst.max(d);
                    assert!(
                        d <= SPAN_MAX_ABS,
                        "row {r} span ({s}, {w}) class {class}: |Δ| {d:e}"
                    );
                }
            }
        }
    }
    assert_eq!(at, logits.len(), "every oracle logit belongs to a row");
    eprintln!(
        "span probabilities: max |Δ| {worst:.3e} over {} rows",
        got.len()
    );
    Ok(())
}

/// What the engine leases before a GLiNER set loads comes from `describe_encoder`, which reads
/// `gliner_config.json` alone: it must describe the model the export then builds, and its FP32
/// footprint must be every exported tensor at four bytes.
#[test]
fn describing_a_gliner_snapshot_gives_the_exports_model_and_footprint() -> TestResult {
    let name = "deberta-gliner";
    let exported = export_tiny(name)?;
    let described = ot_encoder::export::describe_encoder(
        &tiny_dir(name),
        &common::options(name, ot_encoder::manifest::WeightDtype::F32),
    )?;
    let full = exported.manifest();
    assert_eq!(
        (described.family, &described.dims, &described.head),
        (full.family, &full.dims, &full.head)
    );
    assert_eq!(described.max_seq_length, full.max_seq_length);
    assert_eq!(described.relative, full.relative);
    let fp = ot_encoder::runner::footprint_at(&described, ot_encoder::program::Precision::Fp32)?;
    let stored: u64 = full
        .tensors
        .values()
        .map(|t| 4 * t.shape.iter().product::<usize>() as u64)
        .sum();
    assert_eq!(fp.weights_bytes, stored);
    Ok(())
}

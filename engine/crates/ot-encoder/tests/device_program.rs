//! The device pass's bookkeeping on the CPU (plan section 7.3, RF-E2): the program the CUDA
//! backend runs, executed by the host emulation ([`ot_encoder::emulate`]), against the FP32
//! host reference ([`HostEncoder`]) on the seven tiny BERT-family models and the two tiny
//! relative-attention ones (MPNet, the DeBERTa-v2 GLiNER backbone).
//!
//! In the FP32 oracle mode the program must agree with the reference to FP32 noise at every
//! stage, so any wrong buffer, length, weight, residual, pass split or head shows up here; at
//! FP16 it must stay within FP16 noise.

mod common;

use common::{RELPOS, TINY, TestResult, export_tiny, tiny_batch};
use ot_encoder::emulate::{EmulatedEncoder, Precision};
use ot_encoder::graph::PassKey;
use ot_encoder::head::{Activation, Head};
use ot_encoder::program::Op;
use ot_encoder::reference::Stages;
use ot_encoder::reference::bert::HostEncoder;
use ot_encoder::runner::{Programs, valid_tokens};
use ot_encoder::weights::TensorSource;
use ot_encoder::{EncoderBackend, Output, TokenBatch};
use ot_whisper::parity::compare_f32;

/// FP32 noise: the program and the reference sum in other orders.
const FP32_REL_L2: f64 = 1e-6;
/// FP16 storage of every activation of the two-layer tiny models.
const FP16_REL_L2: f64 = 5e-3;

fn flat(output: &Output) -> Vec<f32> {
    match output {
        Output::Scores { logits, scores, .. } => logits.iter().chain(scores).copied().collect(),
        Output::Embeddings { values, .. }
        | Output::Tokens { values, .. }
        | Output::Frames { logits: values, .. } => values.clone(),
    }
}

/// The reference's stages at the valid tokens, as the device stages are returned.
fn reference_stages(host: &HostEncoder, batch: &TokenBatch) -> TestResult<Stages> {
    let mut stages = Stages::new();
    host.hidden(batch, Some(&mut stages))?;
    let d = host.manifest().dims.hidden_size;
    Ok(stages
        .into_iter()
        .map(|(k, v)| (k, valid_tokens(&v, batch.seq(), batch.lengths(), d)))
        .collect())
}

fn rel_l2(ours: &[f32], want: &[f32]) -> TestResult<f64> {
    Ok(compare_f32(ours, want)?.rel_l2)
}

fn check_model(name: &str, precision: Precision, limit: f64) -> TestResult {
    let exported = export_tiny(name)?;
    let host = HostEncoder::new(&exported)?;
    let device = EmulatedEncoder::new(&exported, precision)?;
    let batch = tiny_batch(name)?;
    let want = reference_stages(&host, &batch)?;
    let (got, output) = device.stages(&batch)?;
    assert_eq!(
        got.keys().collect::<Vec<_>>(),
        want.keys().collect::<Vec<_>>(),
        "{name}: stage names"
    );
    for (stage, values) in &want {
        let err = rel_l2(&got[stage], values)?;
        assert!(
            err <= limit,
            "{name} {stage}: rel_l2 {err:.3e} > {limit:.1e}"
        );
    }
    let reference = host.run(&batch)?;
    let err = rel_l2(&flat(&output), &flat(&reference))?;
    assert!(err <= limit, "{name} head: rel_l2 {err:.3e} > {limit:.1e}");
    Ok(())
}

#[test]
fn the_fp32_program_reproduces_the_host_reference_on_every_tiny_model() -> TestResult {
    for name in TINY {
        check_model(name, Precision::Fp32, FP32_REL_L2)?;
    }
    Ok(())
}

#[test]
fn the_fp16_program_stays_within_fp16_noise() -> TestResult {
    for name in TINY {
        check_model(name, Precision::Fp16, FP16_REL_L2)?;
    }
    Ok(())
}

#[test]
fn the_relative_families_programs_reproduce_the_host_reference() -> TestResult {
    for name in RELPOS {
        check_model(name, Precision::Fp32, FP32_REL_L2)?;
        check_model(name, Precision::Fp16, FP16_REL_L2)?;
    }
    Ok(())
}

#[test]
fn mpnet_reads_its_bias_table_in_fp32_and_deberta_sizes_its_scratch() -> TestResult {
    let key = PassKey {
        class: 4,
        bucket: 64,
    };
    let mpnet = export_tiny("mpnet-st")?;
    let mut programs = Programs::new(mpnet.manifest())?;
    let program = programs.get(key)?.clone();
    assert!(program.f32_weights().contains(&"rel.bias".to_string()));
    let layers = mpnet.manifest().dims.num_layers;
    let biased = program
        .ops
        .iter()
        .filter(|op| matches!(op, Op::RelBiasAttention { .. }))
        .count();
    assert_eq!(biased, layers, "one relative-bias attention per layer");
    assert!(
        !program
            .ops
            .iter()
            .any(|op| matches!(op, Op::Attention { .. }))
    );
    assert_eq!(program.needs().rel, [0, 0]);

    let deberta = export_tiny("deberta-gliner")?;
    let mut programs = Programs::new(deberta.manifest())?;
    let program = programs.get(key)?;
    // 4 rows x 4 heads x 64 positions; scores rows of 64, c2p/p2c rows of 2 x 8 buckets.
    assert_eq!(program.needs().rel, [4 * 4 * 64 * 64, 4 * 4 * 64 * 16]);
    assert!(program.ops.iter().any(|op| matches!(
        op,
        Op::Embed {
            positions: false,
            mask_padded: true,
            ..
        }
    )));
    Ok(())
}

/// `n` rows cycling through the tiny batch's rows, unpadded.
fn many_rows(batch: &TokenBatch, n: usize, pad: u32) -> TestResult<TokenBatch> {
    let rows: Vec<Vec<u32>> = (0..n)
        .map(|i| {
            let r = i % batch.rows();
            batch.row_ids(r)[..batch.lengths()[r]].to_vec()
        })
        .collect();
    let types: Option<Vec<Vec<u32>>> = (0..n)
        .map(|i| {
            let r = i % batch.rows();
            batch.row_types(r).map(|t| t[..batch.lengths()[r]].to_vec())
        })
        .collect();
    Ok(TokenBatch::from_rows(&rows, types.as_deref(), pad)?)
}

#[test]
fn a_batch_of_several_passes_keeps_every_row_in_place() -> TestResult {
    // 70 rows of at most 11 tokens: a pass of 64 rows and one of 8 (6 used), both at bucket 64.
    for name in ["bert-cls", "roberta-st", "mpnet-st", "deberta-gliner"] {
        let exported = export_tiny(name)?;
        let host = HostEncoder::new(&exported)?;
        let device = EmulatedEncoder::new(&exported, Precision::Fp32)?;
        let pad = exported.manifest().dims.pad_token_id;
        let batch = many_rows(&tiny_batch(name)?, 70, pad)?;
        let (want, got) = (host.run(&batch)?, device.run(&batch)?);
        let (want, got) = (flat(&want), flat(&got));
        assert_eq!(got.len(), want.len(), "{name}: output length");
        let err = rel_l2(&got, &want)?;
        assert!(err <= FP32_REL_L2, "{name}: rel_l2 {err:.3e}");
    }
    Ok(())
}

#[test]
fn the_head_activation_follows_the_manifest() -> TestResult {
    // bert-cls is multi-label (toxic-bert's problem type): per-label sigmoid, never a softmax.
    let exported = export_tiny("bert-cls")?;
    let manifest = exported.manifest().clone();
    let Head::Classify { activation, .. } = manifest.head.clone() else {
        panic!("bert-cls is a classifier");
    };
    assert_eq!(activation, Activation::Sigmoid);
    let mut programs = Programs::new(&manifest)?;
    let program = programs.get(PassKey {
        class: 4,
        bucket: 64,
    })?;
    assert!(
        program
            .ops
            .iter()
            .any(|op| matches!(op, Op::Sigmoid { .. }))
    );
    assert!(
        !program
            .ops
            .iter()
            .any(|op| matches!(op, Op::Softmax { .. }))
    );

    let device = EmulatedEncoder::new(&exported, Precision::Fp32)?;
    let Output::Scores {
        labels,
        logits,
        scores,
    } = device.run(&tiny_batch("bert-cls")?)?
    else {
        panic!("scores expected");
    };
    for (l, s) in logits.iter().zip(&scores) {
        let sigmoid = 1.0 / (1.0 + (-f64::from(*l)).exp());
        assert!((f64::from(*s) - sigmoid).abs() < 1e-6, "{l} -> {s}");
    }
    let row_sum: f32 = scores[..labels.len()].iter().sum();
    assert!((row_sum - 1.0).abs() > 1e-3, "the scores of a row sum to 1");
    Ok(())
}

#[test]
fn a_cross_encoder_scores_the_query_passage_order_it_was_given() -> TestResult {
    use ot_encoder::pair::PairTemplate;
    let exported = export_tiny("bert-ce")?;
    let host = HostEncoder::new(&exported)?;
    let device = EmulatedEncoder::new(&exported, Precision::Fp32)?;
    let template = PairTemplate {
        family: exported.manifest().family,
        cls: 2,
        sep: 3,
        pad: 0,
    };
    let (query, passage): (&[u32], &[u32]) = (&[40, 41, 42], &[50, 51, 52, 53, 54]);
    let batch = template.batch(&[(query, passage), (passage, query)])?;
    assert_eq!(batch.row_ids(0)[..5], [2, 40, 41, 42, 3]);
    assert_eq!(
        batch.row_types(0).map(|t| t[4..6].to_vec()),
        Some(vec![0, 1])
    );
    let (want, got) = (host.run(&batch)?, device.run(&batch)?);
    let (want, got) = (flat(&want), flat(&got));
    assert!(rel_l2(&got, &want)? <= FP32_REL_L2);
    // The cross-encoder's score is its raw logit, and the two orders score differently.
    assert!(
        (got[0] - got[1]).abs() > 1e-4,
        "swapped pairs score alike: {got:?}"
    );
    Ok(())
}

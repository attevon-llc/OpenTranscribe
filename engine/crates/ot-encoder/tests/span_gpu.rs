//! GLiNER-PII's span model on the GPU ([`CudaSpan`]) against gliner 0.2.30 FP32 on the CPU
//! (plan section 3.1 row 11: span probabilities within [`SCORE_ABS`]), on the ids and word
//! starts the oracle recorded (`scripts/encoder_oracle/gliner_refs.py`, the app's 26 labels,
//! Presidio's 250-character chunks), so the tokenizer is not part of this comparison
//! (`ot-engine-text`'s GLiNER tests cover it).
//!
//! Runs only with `OT_ENCODER_REQUIRE_GPU=1` (then it fails rather than skips without a GPU or
//! the oracle files), never on GPU 0; the `nspan` and `nlstm` kernel areas must be built
//! (`scripts/kernel-builder.sh build --project nn`):
//!
//! ```text
//! CUDA_DEVICE_ORDER=PCI_BUS_ID CUDA_VISIBLE_DEVICES=1 OT_ENCODER_REQUIRE_GPU=1 \
//! OT_GLINER_REFS_DIR=/mnt/nvm/repos/transcribe-app/.claude/work/model-parity/gliner-refs \
//!     cargo test --release -p ot-encoder --features kernels --test span_gpu -- --nocapture --test-threads 1
//! ```
//!
//! The oracle files are checked against `ot-engine-text/tests/fixtures/gliner_refs.sha256`
//! before they are read; the weights are the converted mirror pinned by sha256.

#![expect(
    clippy::unwrap_used,
    clippy::panic,
    reason = "helpers outside #[test] fns: any failure must fail the test"
)]

mod gliner_refs;

use std::sync::Arc;
use std::time::Instant;

use gliner_refs::{Case, Row, batch, case, compare, model};
use ot_encoder::device::{CudaSpan, EncoderDevice, Launch};
use ot_encoder::manifest::WeightDtype;
use ot_encoder::program::Precision;
use ot_encoder::span::{SpanBackend, SpanScores};

/// The plan's bound on a span probability (section 3.1 row 11).
const SCORE_ABS: f32 = 2e-3;

/// The FP32 backbone's bound here: a fifth of [`SCORE_ABS`].
const FP32_ABS: f32 = SCORE_ABS / 5.0;

fn device() -> Option<Arc<EncoderDevice>> {
    if std::env::var("OT_ENCODER_REQUIRE_GPU").as_deref() != Ok("1") {
        eprintln!("skipped: set OT_ENCODER_REQUIRE_GPU=1 to run the CUDA span tests");
        return None;
    }
    let visible = std::env::var("CUDA_VISIBLE_DEVICES").unwrap_or_default();
    if visible.trim().is_empty()
        || visible
            .split(',')
            .any(|c| c.trim() == "0" || c.trim().parse::<u32>().is_err())
    {
        panic!("refused: CUDA_VISIBLE_DEVICES={visible:?} must name allowed cards, never GPU 0");
    }
    Some(EncoderDevice::open(0).unwrap())
}

#[test]
fn span_probabilities_track_gliner_within_the_plan_bound() {
    let Some(device) = device() else {
        return;
    };
    let exported = model(WeightDtype::F16);
    let graphs = CudaSpan::new(Arc::clone(&device), &exported, Launch::Graphs).unwrap();
    let eager = CudaSpan::new(Arc::clone(&device), &exported, Launch::Eager).unwrap();
    for name in ["pii", "e21", "edge"] {
        let (case, logits) = case(name);
        let batch = batch(&case);
        let first = graphs.scores(&batch).unwrap();
        let started = Instant::now();
        let replay = graphs.scores(&batch).unwrap();
        let took = started.elapsed();
        assert_eq!(
            first, replay,
            "{name}: the replay differs from the first run"
        );
        assert_eq!(
            eager.scores(&batch).unwrap(),
            replay,
            "{name}: graphs differ from eager"
        );
        let (worst, mean) = compare(name, &case, &replay, &logits);
        eprintln!(
            "{name}: {} rows, max |Δ| {worst:.3e}, mean |Δ| {mean:.3e}, {:.2} ms a batch",
            case.rows.len(),
            took.as_secs_f64() * 1e3
        );
        assert!(
            worst <= SCORE_ABS,
            "{name}: max |Δ| {worst:e} > {SCORE_ABS:e}"
        );
    }
    eprintln!(
        "head scratch: {} MiB",
        graphs.scratch_bytes().unwrap() >> 20
    );
}

/// The FP32 mode ([`Precision::Fp32`], FP32 weights): the backbone in FP32, the head as at FP16.
/// Same checks as the FP16 test, with a fifth of the plan's bound ([`FP32_ABS`]): the FP32 host
/// reference is within 7.7e-7 of gliner, so what remains is the head's FP16 rounding (measured
/// on GPU 1, 2026-12-06: pii max |Δ| 1.7e-4, against 2.0e-3 with the FP16 backbone).
#[test]
fn the_fp32_backbone_tracks_gliner_far_inside_the_plan_bound() {
    let Some(device) = device() else {
        return;
    };
    let exported = model(WeightDtype::F32);
    let open = |launch| {
        CudaSpan::with_precision(Arc::clone(&device), &exported, launch, Precision::Fp32).unwrap()
    };
    let (graphs, eager) = (open(Launch::Graphs), open(Launch::Eager));
    let fp16 = CudaSpan::new(
        Arc::clone(&device),
        &model(WeightDtype::F16),
        Launch::Graphs,
    )
    .unwrap();
    for name in ["pii", "e21", "edge"] {
        let (case, logits) = case(name);
        let batch = batch(&case);
        let first = graphs.scores(&batch).unwrap();
        let started = Instant::now();
        let replay = graphs.scores(&batch).unwrap();
        let took = started.elapsed();
        assert_eq!(
            first, replay,
            "{name}: the replay differs from the first run"
        );
        assert_eq!(
            eager.scores(&batch).unwrap(),
            replay,
            "{name}: graphs differ from eager"
        );
        fp16.scores(&batch).unwrap();
        let started = Instant::now();
        fp16.scores(&batch).unwrap();
        let took16 = started.elapsed();
        let (worst, mean) = compare(name, &case, &replay, &logits);
        eprintln!(
            "{name} FP32: {} rows, max |Δ| {worst:.3e}, mean |Δ| {mean:.3e}, {:.2} ms a batch \
             (FP16 {:.2} ms)",
            case.rows.len(),
            took.as_secs_f64() * 1e3,
            took16.as_secs_f64() * 1e3
        );
        assert!(
            worst <= FP32_ABS,
            "{name}: max |Δ| {worst:e} > {FP32_ABS:e}"
        );
    }
}

#[test]
fn each_row_gets_what_it_gets_alone() {
    let Some(device) = device() else {
        return;
    };
    let model = CudaSpan::new(device, &model(WeightDtype::F16), Launch::Graphs).unwrap();
    let (case, _) = case("pii");
    let together = model.scores(&batch(&case)).unwrap();
    let alone: Vec<SpanScores> = case
        .rows
        .iter()
        .take(6)
        .flat_map(|r| {
            let one = Case {
                rows: vec![Row {
                    words: r.words.clone(),
                    input_ids: r.input_ids.clone(),
                    words_mask: r.words_mask.clone(),
                }],
                max_width: case.max_width,
            };
            model.scores(&batch(&one)).unwrap()
        })
        .collect();
    for (r, (a, b)) in alone.iter().zip(&together).enumerate() {
        let worst = a
            .probs
            .iter()
            .zip(&b.probs)
            .map(|(x, y)| (x - y).abs())
            .fold(0.0f32, f32::max);
        eprintln!(
            "row {r}: alone vs in a batch of {}, max |Δ| {worst:.3e}",
            together.len()
        );
        assert!(worst <= SCORE_ABS, "row {r}: {worst:e}");
    }
}

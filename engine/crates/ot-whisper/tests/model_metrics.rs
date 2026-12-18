//! A Whisper lane reports to the engine's per-model metrics: each encode,
//! decode round and alignment as `ot_engine_model_*{model="whisper-large-v3-turbo",op}`, and
//! each copy as `ot_engine_{h2d,d2h}_bytes_total{kind}`, through an adapter over
//! `ot-engine-core`'s `EngineMetrics` and `TransferMeter`. The adapter here is the binding the
//! engine's native backend installs.

#[expect(
    dead_code,
    reason = "the shared synthetic-model helpers of every test binary; this one needs the \
              loader, the inputs, the prompt and the rules"
)]
mod common;

use std::sync::Arc;

use common::{TestResult, features, greedy_oracle, loaded, logit_rules};
use ot_engine_core::StageName;
use ot_engine_core::metrics::{
    EngineMetrics, ModelLabel, ModelOp as EngineOp, ModelOpLabels, ModelOpPhaseLabels, ModelPhase,
};
use ot_engine_core::transfer::{HostMemory, Transfer, TransferKind as EngineKind, TransferMeter};
use ot_whisper::lane::host::{HostLane, ModelStepper};
use ot_whisper::lane::{LaneConfig, LaneRules, LaneShape, LaneWindow, OpenGate, WhisperLane};
use ot_whisper::observe::{Direction, Memory, ModelObserver, ModelOp, TransferKind};
use ot_whisper::reference::search::{Strategy, WindowSearch};

/// `ot-whisper`'s reports as the engine's metrics of one model.
#[derive(Debug)]
struct EngineObserver {
    model: ModelLabel,
    metrics: Arc<EngineMetrics>,
    meter: TransferMeter,
}

impl ModelObserver for EngineObserver {
    fn transfer(&self, direction: Direction, kind: TransferKind, bytes: u64, memory: Memory) {
        let kind = match kind {
            TransferKind::Pcm => EngineKind::Pcm,
            TransferKind::Features => EngineKind::Features,
            TransferKind::Tokens => EngineKind::Tokens,
            TransferKind::Alignment => EngineKind::Alignment,
            TransferKind::Weights | TransferKind::Control => EngineKind::Other,
        };
        let memory = match memory {
            Memory::Pinned => HostMemory::Pinned,
            Memory::Pageable => HostMemory::Pageable,
        };
        let stage = StageName::Asr;
        match direction {
            Direction::H2d => self.meter.h2d(
                None,
                Transfer {
                    kind,
                    bytes,
                    mem: memory,
                    stage,
                },
            ),
            Direction::D2h => self.meter.d2h(
                None,
                Transfer {
                    kind,
                    bytes,
                    mem: memory,
                    stage,
                },
            ),
        }
    }

    fn exec(&self, op: ModelOp, items: usize, seconds: f64) {
        let op = match op {
            ModelOp::Encode => EngineOp::Encode,
            ModelOp::Decode => EngineOp::Decode,
            ModelOp::Align => EngineOp::Align,
        };
        let model = self.model;
        let m = &self.metrics;
        m.model_compute_seconds
            .get_or_create(&ModelOpPhaseLabels {
                model,
                op,
                phase: ModelPhase::Infer,
            })
            .observe(seconds);
        let labels = ModelOpLabels { model, op };
        m.model_batch_size
            .get_or_create(&labels)
            .observe(items as f64);
        m.model_exec_count.get_or_create(&labels).inc();
        m.model_inference_count
            .get_or_create(&labels)
            .inc_by(items as u64);
    }
}

/// The value of the series `name{labels}` in `text`.
fn value(text: &str, series: &str) -> Option<f64> {
    text.lines()
        .find_map(|l| l.strip_prefix(series)?.trim().parse().ok())
}

#[test]
fn a_whisper_lane_reports_its_encodes_and_decode_rounds_as_engine_model_metrics() -> TestResult {
    let loaded = loaded()?;
    let dims = loaded.model.dims();
    let metrics = Arc::new(EngineMetrics::default());
    let observer = Arc::new(EngineObserver {
        model: ModelLabel::WhisperLargeV3Turbo,
        metrics: Arc::clone(&metrics),
        meter: TransferMeter::new(Arc::clone(&metrics)),
    });
    let search = WindowSearch {
        rules: logit_rules(&loaded.weights)?,
        strategy: Strategy::Beam {
            width: 1,
            patience: 1.0,
        },
        length_penalty: 1.0,
        max_new_tokens: Some(4),
        max_initial_timestamp_index: 50,
        num_hypotheses: 1,
        detect_language: false,
    };
    let shape = LaneShape {
        groups: 4,
        width: 1,
        positions: dims.max_target_positions,
        layers: dims.decoder_layers,
        d_model: dims.d_model,
        capture_heads: 0,
        frames: dims.max_source_positions,
        decode_capture: false,
        patience: 1.0,
    };
    let rules = LaneRules::of(&search.rules);
    let stepper = ModelStepper::new(&loaded.model, shape.rows(), shape.positions);
    let config = LaneConfig {
        steps_per_check: 2,
        rules: rules.clone(),
    };
    let mut lane = WhisperLane::new(HostLane::new(stepper, shape, rules), config)?
        .with_observer(Arc::clone(&observer) as Arc<dyn ModelObserver>);
    let prompt = greedy_oracle()?.sequences[0].prompt.clone();
    for tag in 0..3 {
        let input: Arc<[f32]> = Arc::from(features(tag)?);
        let window = LaneWindow {
            input: input.into(),
            prompt: prompt.clone(),
            search: search.clone(),
            align: None,
            capture: false,
            tag,
        };
        lane.admit(window).map_err(|r| r.error)?;
    }
    let mut finished = 0;
    while !lane.is_idle() {
        finished += lane.advance(&mut OpenGate)?.finished.len();
    }
    assert_eq!(finished, 3);
    observer.transfer(Direction::H2d, TransferKind::Pcm, 1_920_000, Memory::Pinned);
    observer.transfer(
        Direction::D2h,
        TransferKind::Alignment,
        4_096,
        Memory::Pinned,
    );

    let text = metrics.render()?;
    let series =
        |name: &str, op: &str| format!("{name}{{model=\"whisper-large-v3-turbo\",op=\"{op}\"}}");
    // Three windows admitted together are one encode of three.
    let encode_exec = value(&text, &series("ot_engine_model_exec_count_total", "encode"));
    let encode_items = value(
        &text,
        &series("ot_engine_model_inference_count_total", "encode"),
    );
    assert_eq!(
        (encode_exec, encode_items),
        (Some(1.0), Some(3.0)),
        "{text}"
    );
    let decode_exec = value(&text, &series("ot_engine_model_exec_count_total", "decode"));
    assert!(decode_exec.is_some_and(|n| n >= 1.0), "{text}");
    let decode_items = value(
        &text,
        &series("ot_engine_model_inference_count_total", "decode"),
    );
    assert!(decode_items.is_some_and(|n| n >= 3.0), "{text}");
    assert_eq!(
        value(&text, "ot_engine_h2d_bytes_total{kind=\"pcm\"}"),
        Some(1_920_000.0)
    );
    assert_eq!(
        value(&text, "ot_engine_d2h_bytes_total{kind=\"alignment\"}"),
        Some(4_096.0)
    );
    Ok(())
}

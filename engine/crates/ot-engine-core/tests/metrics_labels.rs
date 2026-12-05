//! `metrics_have_fixed_label_sets`: the rendered metric names and label keys match the
//! committed snapshot `tests/metrics_labels.snapshot`, so a renamed metric or a new label is a
//! reviewed change (wave-1 plan §2.5, §5.5).

use std::collections::BTreeSet;
use std::sync::Arc;

use ot_engine_core::Class;
use ot_engine_core::StageName;
use ot_engine_core::metrics::{
    ContainerLabel, ContainerLabels, EdgeEnd, EdgeLabels, EdgeName, EngineMetrics,
    ModelClassLabels, ModelLabel, ModelLabels, ModelOp, ModelOpLabels, ModelOpPhaseLabels,
    ModelPhase,
};
use ot_engine_core::transfer::{HostMemory, TransferKind, TransferMeter};

/// Renders with every lazily-created family touched once, and returns `name label,keys` lines.
fn rendered_label_sets() -> Result<BTreeSet<String>, std::fmt::Error> {
    let metrics = Arc::new(EngineMetrics::default());
    let edge = EdgeLabels {
        edge: EdgeName {
            from: StageName::Decode,
            to: EdgeEnd::Stage(StageName::Diarization),
        },
    };
    metrics.edge_depth.get_or_create(&edge).set(0);
    metrics
        .edge_blocked_seconds
        .get_or_create(&edge)
        .inc_by(0.0);
    TransferMeter::new(Arc::clone(&metrics)).h2d(
        None,
        TransferKind::Pcm,
        1,
        HostMemory::Upstream,
        StageName::Diarization,
    );
    let model = ModelLabel::SpeakrsCommunity1;
    metrics
        .decode_first_audio_seconds
        .get_or_create(&ContainerLabels {
            container: ContainerLabel::Mp4,
        })
        .observe(0.1);
    metrics
        .model_queue_seconds
        .get_or_create(&ModelClassLabels {
            model,
            class: Class::Bulk,
        })
        .observe(0.1);
    metrics
        .model_compute_seconds
        .get_or_create(&ModelOpPhaseLabels {
            model,
            op: ModelOp::Embedding,
            phase: ModelPhase::Infer,
        })
        .observe(0.1);
    metrics
        .model_batch_size
        .get_or_create(&ModelOpLabels {
            model,
            op: ModelOp::Embedding,
        })
        .observe(4.0);
    metrics
        .vram_lease_error_bytes
        .get_or_create(&ModelLabels { model })
        .set(0);
    let text = metrics.render()?;
    Ok(text
        .lines()
        .filter(|l| !l.starts_with('#') && !l.is_empty())
        .map(|line| {
            let series = line.rsplit_once(' ').map_or(line, |(s, _)| s);
            let (name, labels) = series.split_once('{').unwrap_or((series, ""));
            let name = name
                .trim_end_matches("_bucket")
                .trim_end_matches("_sum")
                .trim_end_matches("_count");
            let keys: Vec<&str> = labels
                .trim_end_matches('}')
                .split(',')
                .filter_map(|kv| kv.split_once('=').map(|(k, _)| k))
                .filter(|k| *k != "le")
                .collect();
            format!("{name} {}", keys.join(",")).trim_end().to_owned()
        })
        .collect())
}

#[test]
fn metrics_have_fixed_label_sets() {
    let got: Vec<String> = rendered_label_sets().unwrap().into_iter().collect();
    let want: Vec<&str> = include_str!("metrics_labels.snapshot")
        .lines()
        .filter(|l| !l.starts_with('#') && !l.is_empty())
        .collect();
    assert_eq!(
        got,
        want,
        "metric names or label keys changed; if intended, replace tests/metrics_labels.snapshot \
         with:\n{}",
        got.join("\n")
    );
}

#[test]
fn every_metric_of_the_plan_is_registered() {
    let names: BTreeSet<String> = rendered_label_sets()
        .unwrap()
        .into_iter()
        .filter_map(|l| l.split(' ').next().map(str::to_owned))
        .collect();
    // Wave-1 plan §2.5, in table order.
    for name in [
        "ot_engine_jobs_total",
        "ot_engine_stage_seconds",
        "ot_engine_stage_inflight",
        "ot_engine_edge_depth",
        "ot_engine_edge_blocked_seconds_total",
        "ot_engine_queue_depth",
        "ot_engine_admission_rejections_total",
        "ot_engine_inflight_audio_seconds",
        "ot_engine_deferred_release_audio_seconds",
        "ot_engine_job_rtf",
        "ot_engine_h2d_bytes_total",
        "ot_engine_d2h_bytes_total",
        "ot_engine_pcie_copies_total",
        "ot_engine_host_pcm_bytes",
        "ot_engine_decode_first_audio_seconds",
        "ot_engine_decode_bytes_read_total",
        "ot_engine_decode_object_bytes_total",
        "ot_engine_decode_audio_seconds_total",
        "ot_engine_decode_wall_seconds_total",
        "ot_engine_model_queue_seconds",
        "ot_engine_model_compute_seconds",
        "ot_engine_model_batch_size",
        "ot_engine_model_inference_count_total",
        "ot_engine_model_exec_count_total",
        "ot_engine_model_pending",
        "ot_engine_model_request_total",
        "ot_engine_model_loaded",
        "ot_engine_vram_bytes",
        "ot_engine_vram_lease_error_bytes",
        "ot_engine_gpu_utilization",
        "ot_engine_gpu_memory_used_bytes",
        "ot_engine_config_info",
    ] {
        assert!(names.contains(name), "{name} is not registered");
    }
}

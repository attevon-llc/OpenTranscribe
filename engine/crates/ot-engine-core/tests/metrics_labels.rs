//! `metrics_have_fixed_label_sets`: the rendered metric names and label keys match the
//! committed snapshot `tests/metrics_labels.snapshot`, so a renamed metric or a new label is a
//! reviewed change. `metric_names_follow_the_prometheus_practices`:
//! every name follows Prometheus' naming practices.

use std::collections::BTreeSet;
use std::sync::Arc;

use ot_engine_core::Class;
use ot_engine_core::StageName;
use ot_engine_core::metrics::{
    ContainerLabel, ContainerLabels, EdgeEnd, EdgeLabels, EdgeName, EngineMetrics,
    ModelClassLabels, ModelLabel, ModelLabels, ModelOp, ModelOpLabels, ModelOpPhaseLabels,
    ModelPhase, SchedAdjustLabels, SchedDirection, TuneFileLabels, TuneOutcome, WhisperCheckLabels,
    WhisperCheckPhase, WhisperStepKind, WhisperStepLabels,
};
use ot_engine_core::transfer::{HostMemory, Transfer, TransferKind, TransferMeter};

/// Renders with every lazily-created family touched once.
fn rendered() -> Result<String, std::fmt::Error> {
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
        Transfer {
            kind: TransferKind::Pcm,
            bytes: 1,
            mem: HostMemory::Upstream,
            stage: StageName::Diarization,
        },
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
    metrics
        .model_load_seconds
        .get_or_create(&ModelLabels { model })
        .observe(1.0);
    metrics
        .registry_wait_seconds
        .get_or_create(&ModelLabels { model })
        .observe(0.0);
    let whisper = ModelLabel::WhisperLargeV3Turbo;
    metrics
        .whisper_lane_group_steps
        .get_or_create(&WhisperStepLabels {
            model: whisper,
            kind: WhisperStepKind::Replay,
        })
        .inc();
    metrics
        .tune_file
        .get_or_create(&TuneFileLabels {
            model: whisper,
            outcome: TuneOutcome::Stale,
        })
        .inc();
    metrics
        .whisper_check_seconds
        .get_or_create(&WhisperCheckLabels {
            model: whisper,
            phase: WhisperCheckPhase::WaitGraph,
        })
        .observe(0.01);
    metrics
        .live
        .sched_adjust
        .get_or_create(&SchedAdjustLabels {
            direction: SchedDirection::Shrink,
        })
        .inc();
    metrics
        .live
        .sched_batch_cap
        .get_or_create(&ModelLabels { model })
        .set(1);
    metrics.render()
}

/// The `name label,keys` lines of [`rendered`].
fn rendered_label_sets() -> Result<BTreeSet<String>, std::fmt::Error> {
    Ok(rendered()?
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
    // The engine's metric names, in table order.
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
        "ot_engine_decode_read_bytes_total",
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
        "ot_engine_model_load_seconds",
        "ot_engine_model_evictions_total",
        "ot_engine_registry_wait_seconds",
        "ot_engine_whisper_lane_group_steps_total",
        "ot_engine_whisper_check_seconds",
        "ot_engine_vram_bytes",
        "ot_engine_vram_lease_error_bytes",
        "ot_engine_gpu_utilization_ratio",
        "ot_engine_gpu_memory_used_bytes",
        "ot_engine_config_info",
        "ot_engine_live_tick_seconds",
        "ot_engine_live_tick_chunks",
        "ot_engine_live_window_queue_seconds",
        "ot_engine_live_window_compute_seconds",
        "ot_engine_live_word_latency_seconds",
        "ot_engine_live_eou_latency_seconds",
        "ot_engine_live_speaker_label_seconds",
        "ot_engine_live_identity_seconds",
        "ot_engine_live_vad_seconds",
    ] {
        assert!(names.contains(name), "{name} is not registered");
    }
}

/// The live latency rows are prefilled for the engines that feed them, and their buckets step by
/// at most 1.5x between 4 ms and 1 s (plan 6.1 M1): a 150 ms bound is not lost inside 128-256 ms.
#[test]
fn live_latency_rows_are_prefilled_with_fine_buckets() {
    let text = rendered().unwrap();
    for series in [
        r#"ot_engine_live_tick_seconds_count{engine="nvidia_streaming",phase="feed"} 0"#,
        r#"ot_engine_live_tick_seconds_count{engine="nvidia_streaming",phase="process"} 0"#,
        r#"ot_engine_live_tick_seconds_count{engine="nvidia_streaming",phase="answer"} 0"#,
        r#"ot_engine_live_tick_chunks_count{engine="nvidia_streaming"} 0"#,
        r#"ot_engine_live_window_queue_seconds_count{engine="parakeet"} 0"#,
        r#"ot_engine_live_window_compute_seconds_count{engine="whisper"} 0"#,
        r#"ot_engine_live_word_latency_seconds_count{engine="nvidia_streaming",kind="partial"} 0"#,
        r#"ot_engine_live_word_latency_seconds_count{engine="parakeet",kind="final"} 0"#,
        r#"ot_engine_live_eou_latency_seconds_count{engine="whisper"} 0"#,
        "ot_engine_live_speaker_label_seconds_count 0",
        "ot_engine_live_identity_seconds_count 0",
        "ot_engine_live_vad_seconds_count 0",
    ] {
        assert!(text.lines().any(|l| l == series), "missing `{series}`");
    }
    let prefix =
        r#"ot_engine_live_tick_seconds_bucket{engine="nvidia_streaming",phase="process",le=""#;
    let bounds: Vec<f64> = text
        .lines()
        .filter_map(|l| l.strip_prefix(prefix))
        .filter_map(|l| l.split('"').next())
        .filter_map(|le| le.parse().ok())
        .collect();
    let inside: Vec<f64> = bounds
        .iter()
        .copied()
        .filter(|b| (0.004..=1.0).contains(b))
        .collect();
    assert!(inside.len() > 10, "{bounds:?}");
    for pair in inside.windows(2) {
        assert!(pair[1] / pair[0] <= 1.5 + 1e-9, "{pair:?} in {bounds:?}");
    }
}

/// The Prometheus naming practices (<https://prometheus.io/docs/practices/naming/>) and the text
/// exposition format (<https://prometheus.io/docs/instrumenting/exposition_formats/>), checked on
/// every family the engine renders:
/// - one `ot_engine_` prefix, snake_case;
/// - a `# HELP` and a `# TYPE` per family;
/// - base units only (`seconds`, `bytes`; no milliseconds, kilobytes or percent), as the last
///   word of the name before `_total`;
/// - `_total` on counters and on nothing else;
/// - a value from 0 to 1 (its help says so) is a ratio: `_ratio` suffix.
#[test]
fn metric_names_follow_the_prometheus_practices() {
    let text = rendered().unwrap();
    let mut help = BTreeSet::new();
    let mut types = Vec::new();
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("# HELP ") {
            let (name, doc) = rest.split_once(' ').unwrap_or((rest, ""));
            help.insert((name.to_owned(), doc.to_owned()));
        } else if let Some(rest) = line.strip_prefix("# TYPE ") {
            let (name, kind) = rest.split_once(' ').unwrap_or((rest, ""));
            types.push((name.to_owned(), kind.to_owned()));
        }
    }
    assert!(!types.is_empty());
    for (name, kind) in &types {
        assert!(
            name.starts_with("ot_engine_")
                && name
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_'),
            "{name}: one ot_engine_ prefix, snake_case"
        );
        let doc = help
            .iter()
            .find(|(n, _)| n == name)
            .map(|(_, d)| d.as_str())
            .unwrap_or_else(|| panic!("{name} has no # HELP"));
        for bad in [
            "_ms",
            "millisecond",
            "_kb",
            "_mb",
            "_kib",
            "_mib",
            "percent",
            "_minutes",
        ] {
            assert!(!name.contains(bad), "{name}: base units only ({bad})");
        }
        let words: Vec<&str> = name.trim_end_matches("_total").split('_').collect();
        for unit in ["seconds", "bytes"] {
            if let Some(at) = words.iter().position(|w| *w == unit) {
                assert_eq!(at, words.len() - 1, "{name}: the unit is the last word");
            }
        }
        assert_eq!(
            name.ends_with("_total"),
            kind == "counter",
            "{name} ({kind}): _total on counters and only on counters"
        );
        if doc.contains("0 to 1") {
            assert!(
                name.ends_with("_ratio"),
                "{name}: a 0 to 1 value is a ratio"
            );
        }
    }
}

/// `/healthz` lists what is on the card, not what is registered: a load adds the model and sets
/// its gauge, an unload removes it, and a model without a label is listed all the same.
#[test]
fn residency_feeds_the_gauge_and_the_resident_list() {
    let metrics = EngineMetrics::default();
    metrics.model_residency("parakeet-tdt-0_6b-v3", true);
    metrics.model_residency("nemotron-speech-streaming-en-0_6b-lookahead-6", true);
    metrics.model_residency("a-model-without-a-label", true);
    metrics.model_residency("parakeet-tdt-0_6b-v3", false);
    assert_eq!(
        metrics.resident_models(),
        [
            "a-model-without-a-label",
            "nemotron-speech-streaming-en-0_6b-lookahead-6"
        ]
    );
    let text = metrics.render().unwrap();
    assert!(text.contains(
        "ot_engine_model_loaded{model=\"nemotron-speech-streaming-en-0_6b-lookahead-6\"} 1"
    ));
    assert!(text.contains("ot_engine_model_loaded{model=\"parakeet-tdt-0_6b-v3\"} 0"));
}

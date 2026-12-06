//! The decode metrics land in the engine registry under their plan names and label values.

use std::time::Duration;

use ot_engine_audio::decoder::ContainerKind;
use ot_engine_audio::metrics::{DecodeMetrics, FailureReason};
use ot_engine_audio::spool::PcmFormat;
use ot_engine_core::metrics::EngineMetrics;

#[test]
fn decode_metrics_are_rendered_with_their_labels() {
    let metrics = EngineMetrics::default();
    let sink: &dyn DecodeMetrics = &metrics;
    sink.failure(FailureReason::Seccomp);
    sink.failure(FailureReason::Seccomp);
    sink.first_audio(ContainerKind::Matroska, Duration::from_millis(400));
    sink.decoded(Duration::from_secs(60), Duration::from_secs(2));
    sink.bytes(1_000, 10_000);
    sink.host_pcm_bytes(PcmFormat::F32, 4_000);
    sink.host_pcm_bytes(PcmFormat::F32, -1_000);
    sink.unreaped_children(1);
    let text = metrics.render().unwrap();
    for expected in [
        r#"ot_engine_decode_failures_total{reason="seccomp"} 2"#,
        r#"ot_engine_decode_failures_total{reason="timeout"} 0"#,
        r#"ot_engine_decode_first_audio_seconds_count{container="matroska"} 1"#,
        "ot_engine_decode_audio_seconds_total 60.0",
        "ot_engine_decode_wall_seconds_total 2.0",
        "ot_engine_decode_read_bytes_total 1000",
        "ot_engine_decode_object_bytes_total 10000",
        r#"ot_engine_host_pcm_bytes{format="f32"} 3000"#,
        "ot_engine_decode_unreaped_children 1",
    ] {
        assert!(
            text.lines().any(|l| l == expected),
            "missing {expected}\n{text}"
        );
    }
}

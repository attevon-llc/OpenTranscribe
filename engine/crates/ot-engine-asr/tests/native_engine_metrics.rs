//! The native Whisper backend's reports land in the engine's per-model metrics: each encode,
//! decode round and alignment as `ot_engine_model_*{model="whisper-large-v3-turbo",op}`, and each
//! copy as `ot_engine_{h2d,d2h}_bytes_total{kind}`, through [`EngineObserver`], the adapter the
//! server installs as the [`Budget`]'s observer. A job runs on the synthetic Whisper on the FP32
//! host reference lane.

#![cfg(feature = "native")]

use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::whisper::native::{
    Budget, EngineObserver, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_engine_core::metrics::{EngineMetrics, ModelLabel};
use ot_whisper::observe::{Direction, Memory, ModelObserver, TransferKind};

mod native_support;

use native_support::{Res, audio, batcher, descriptor, model, run, windows};

fn backend(dir: &Path, observer: Arc<dyn ModelObserver>) -> Res<NativeWhisper> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
            decode_capture: false,
        },
        batcher: batcher(256),
        budget: Budget {
            observer,
            ..Budget::default()
        },
        residence: NativeResidence::Fixed,
    };
    Ok(NativeWhisper::start(
        descriptor()?,
        &config,
        Arc::new(|_| {}),
    )?)
}

/// The value of the series `name{labels}` in `text`.
fn value(text: &str, series: &str) -> Option<f64> {
    text.lines()
        .find_map(|l| l.strip_prefix(series)?.trim().parse().ok())
}

fn series(name: &str, op: &str) -> String {
    format!("{name}{{model=\"whisper-large-v3-turbo\",op=\"{op}\"}}")
}

#[test]
fn a_job_reports_its_encodes_decode_rounds_and_alignments_as_engine_model_metrics() -> Res {
    let dir = model()?;
    let metrics = Arc::new(EngineMetrics::default());
    let observer = Arc::new(EngineObserver::new(
        ModelLabel::WhisperLargeV3Turbo,
        Arc::clone(&metrics),
    ));
    let whisper = backend(dir.path(), Arc::clone(&observer) as Arc<dyn ModelObserver>)?;
    let (pcm, chunks) = audio()?;
    let results = run(&whisper, &pcm, windows(&chunks, 1))?;
    whisper.shutdown(Duration::from_secs(30))?;
    let answered = f64::from(u32::try_from(results.len())?);
    assert!(answered > 0.0);

    let text = metrics.render()?;
    for op in ["encode", "decode", "align"] {
        let execs = value(&text, &series("ot_engine_model_exec_count_total", op));
        assert!(execs.is_some_and(|n| n >= 1.0), "no {op} exec: {text}");
        let items = value(&text, &series("ot_engine_model_inference_count_total", op));
        assert!(
            items.is_some_and(|n| n >= answered),
            "{op} items below the {answered} windows answered: {text}"
        );
    }
    // Every window is encoded exactly once.
    assert_eq!(
        value(
            &text,
            &series("ot_engine_model_inference_count_total", "encode")
        ),
        Some(answered),
        "{text}"
    );
    Ok(())
}

#[test]
fn a_copy_is_counted_under_its_direction_and_the_engines_kind() -> Res {
    let metrics = Arc::new(EngineMetrics::default());
    let observer = EngineObserver::new(ModelLabel::WhisperLargeV3Turbo, Arc::clone(&metrics));
    observer.transfer(Direction::H2d, TransferKind::Pcm, 1_920_000, Memory::Pinned);
    observer.transfer(
        Direction::D2h,
        TransferKind::Alignment,
        4_096,
        Memory::Pinned,
    );
    // The engine has no kind of its own for weights and control words.
    observer.transfer(Direction::H2d, TransferKind::Weights, 7, Memory::Pageable);
    observer.transfer(Direction::H2d, TransferKind::Control, 5, Memory::Pageable);
    let text = metrics.render()?;
    for (line, bytes) in [
        ("ot_engine_h2d_bytes_total{kind=\"pcm\"}", 1_920_000.0),
        ("ot_engine_d2h_bytes_total{kind=\"alignment\"}", 4_096.0),
        ("ot_engine_h2d_bytes_total{kind=\"other\"}", 12.0),
    ] {
        assert_eq!(value(&text, line), Some(bytes), "{line}: {text}");
    }
    Ok(())
}

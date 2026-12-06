//! What the native backend's CPU tests share: the synthetic Whisper of O-synth-T (exported from
//! `ot-whisper`'s fixtures) for the FP32 host reference lane, real audio
//! (`backend/tests/fixtures/media/sample_short.wav`) windowed from its recorded Silero
//! probabilities, and a job runner.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::Duration;

use ot_engine_asr::testing::{FakePcm, job_ctx_for};
use ot_engine_asr::whisper::native::{NativeWhisper, TOKENIZER_FILE};
use ot_engine_asr::whisper::plan::{SpeechRules, speech_chunks};
use ot_engine_asr::{
    AsrBackend, AsrOptions, Descriptors, ModelDescriptor, PcmSource, Submission, WindowOutcome,
    WindowSpec, WindowStream, window_channel,
};
use ot_engine_core::{Class, FairnessKey};
use ot_engine_gpu::batcher::BatcherConfig;
use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use serde::Deserialize;
use tokio_util::sync::CancellationToken;

pub(crate) type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn repo() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

/// The synthetic model exported for the runtime, with its tokenizer beside it.
pub(crate) fn model() -> Res<tempfile::TempDir> {
    let src = repo().join("engine/crates/ot-whisper/tests/fixtures/synth/model");
    let dir = tempfile::tempdir()?;
    let options = ExportOptions {
        dtype: WeightDtype::F32,
        repository: Some("opentranscribe/synthetic-whisper".into()),
        revision: Some("fixture".into()),
        license: "NOASSERTION".into(),
    };
    export_whisper(&src, dir.path(), &options)?;
    std::fs::copy(src.join(TOKENIZER_FILE), dir.path().join(TOKENIZER_FILE))?;
    Ok(dir)
}

/// The engine's Whisper descriptor.
pub(crate) fn descriptor() -> Res<ModelDescriptor> {
    Ok(Descriptors::embedded()?
        .by_engine_id("whisper-large-v3-turbo")?
        .clone())
}

/// A batcher of `max_queue_size` windows per class that sends at once.
pub(crate) fn batcher(max_queue_size: usize) -> BatcherConfig {
    BatcherConfig {
        preferred_batch_sizes: Vec::new(),
        max_batch: 8,
        max_queue_delay: Duration::ZERO,
        max_queue_size,
        live_open_max_batch: 1,
        backfill_min_share: 0.0,
    }
}

#[derive(Deserialize)]
struct VadFixture {
    audio_samples: u64,
    probs: Vec<f32>,
}

/// sample_short.wav and its speech chunks (faster-whisper's rules, 160 ms silences).
pub(crate) fn audio() -> Res<(Arc<FakePcm>, Vec<std::ops::Range<u64>>)> {
    let wav = repo().join("backend/tests/fixtures/media/sample_short.wav");
    let samples: Vec<f32> = hound::WavReader::open(wav)?
        .samples::<i16>()
        .map(|s| s.map(|v| f32::from(v) / 32768.0))
        .collect::<Result<_, _>>()?;
    let fixture: VadFixture = serde_json::from_str(&std::fs::read_to_string(
        repo().join("engine/crates/ot-engine-vad/tests/fixtures/silero_v6_sample_short.json"),
    )?)?;
    assert_eq!(fixture.audio_samples, samples.len() as u64);
    let rules = SpeechRules {
        threshold: 0.5,
        neg_threshold: None,
        min_speech_ms: 0,
        min_silence_ms: 160,
        speech_pad_ms: 30,
        max_speech_s: 30,
    };
    let chunks = speech_chunks(&fixture.probs, fixture.audio_samples, &rules);
    assert!(chunks.len() >= 2, "{chunks:?}");
    Ok((Arc::new(FakePcm::complete(samples)), chunks))
}

/// One window per chunk, or the chunks two by two.
pub(crate) fn windows(chunks: &[std::ops::Range<u64>], per: usize) -> Vec<WindowSpec> {
    chunks
        .chunks(per)
        .enumerate()
        .map(|(i, c)| WindowSpec {
            index: i as u32,
            spans: c.to_vec(),
        })
        .collect()
}

pub(crate) fn options() -> AsrOptions {
    AsrOptions {
        language: Some("en".into()),
        beam: 2,
        ..AsrOptions::default()
    }
}

/// Submits job `id` of `class` (results buffered for every window) and returns its stream.
pub(crate) fn submit(
    backend: &NativeWhisper,
    pcm: &FakePcm,
    windows: Vec<WindowSpec>,
    (id, class): (u128, Class),
) -> Res<WindowStream> {
    let (ctx, _permit) = job_ctx_for(id, class, FairnessKey::default(), CancellationToken::new())?;
    let (sink, stream) = window_channel(windows.len());
    backend.submit(
        &ctx,
        PcmSource::Host(pcm),
        &options(),
        Submission { windows, sink },
    )?;
    Ok(stream)
}

/// Every outcome of a stream, in arrival order.
pub(crate) fn collect(mut stream: WindowStream) -> Vec<WindowOutcome> {
    let mut out = Vec::new();
    while let Some(outcome) = stream.blocking_recv() {
        out.push(outcome);
    }
    out
}

/// Submits a bulk job, collects its results in arrival order, and checks every window answered.
pub(crate) fn run(
    backend: &NativeWhisper,
    pcm: &FakePcm,
    windows: Vec<WindowSpec>,
) -> Res<Vec<ot_engine_asr::WindowResult>> {
    let n = windows.len();
    let stream = submit(backend, pcm, windows, (0, Class::Bulk))?;
    let out = collect(stream).into_iter().collect::<Result<Vec<_>, _>>()?;
    assert_eq!(out.len(), n, "every window answered once");
    Ok(out)
}

//! The native Whisper backend end to end on the CPU: the synthetic Whisper of O-synth-T (exported
//! from `ot-whisper`'s fixtures) on the FP32 host reference lane, over real audio
//! (`backend/tests/fixtures/media/sample_short.wav`) windowed from its recorded Silero
//! probabilities. The synthetic model's words are not language; what is checked is the path:
//!
//! - one model, loaded once, serves two jobs submitted at the same time, both complete, and each
//!   job's results equal its results when it runs alone;
//! - every result is calibrated and validated, in window order, with the job's language;
//! - language detection answers one of the model's languages;
//! - options the backend cannot serve are refused before anything is queued.

#![cfg(feature = "native")]

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_engine_asr::testing::{FakePcm, job_ctx};
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeWhisper, TOKENIZER_FILE,
};
use ot_engine_asr::whisper::plan::{SpeechRules, speech_chunks};
use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, Descriptors, LanguageIdentifier, PcmError, PcmRead,
    PcmSource, Submission, Task, WindowResult, WindowSpec, window_channel,
};
use ot_engine_gpu::batcher::BatcherConfig;
use ot_whisper::export::{ExportOptions, export_whisper};
use ot_whisper::manifest::WeightDtype;
use serde::Deserialize;
use tokio_util::sync::CancellationToken;

type Res<T = ()> = Result<T, Box<dyn std::error::Error>>;

fn repo() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../..")
}

/// The synthetic model exported for the runtime, with its tokenizer beside it.
fn model() -> Res<tempfile::TempDir> {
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

fn backend(dir: &Path) -> Res<NativeWhisper> {
    backend_queue(dir, 256)
}

/// The backend with a batcher queue of `max_queue_size` windows per class.
fn backend_queue(dir: &Path, max_queue_size: usize) -> Res<NativeWhisper> {
    let descriptor = Descriptors::embedded()?
        .by_engine_id("whisper-large-v3-turbo")?
        .clone();
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
        },
        batcher: BatcherConfig {
            preferred_batch_sizes: Vec::new(),
            max_batch: 8,
            max_queue_delay: Duration::ZERO,
            max_queue_size,
            live_open_max_batch: 1,
            backfill_min_share: 0.0,
        },
        budget: Budget::default(),
    };
    Ok(NativeWhisper::start(descriptor, &config, Box::new(|_| {}))?)
}

#[derive(Deserialize)]
struct VadFixture {
    audio_samples: u64,
    probs: Vec<f32>,
}

/// sample_short.wav and its speech chunks (faster-whisper's rules, 160 ms silences).
fn audio() -> Res<(Arc<FakePcm>, Vec<std::ops::Range<u64>>)> {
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
fn windows(chunks: &[std::ops::Range<u64>], per: usize) -> Vec<WindowSpec> {
    chunks
        .chunks(per)
        .enumerate()
        .map(|(i, c)| WindowSpec {
            index: i as u32,
            spans: c.to_vec(),
        })
        .collect()
}

fn options() -> AsrOptions {
    AsrOptions {
        language: Some("en".into()),
        beam: 2,
        ..AsrOptions::default()
    }
}

/// Submits a job and collects its results in arrival order.
fn run(backend: &NativeWhisper, pcm: &FakePcm, windows: Vec<WindowSpec>) -> Res<Vec<WindowResult>> {
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let n = windows.len();
    let (sink, mut stream) = window_channel(n);
    backend.submit(
        &ctx,
        PcmSource::Host(pcm),
        &options(),
        Submission { windows, sink },
    )?;
    let mut out = Vec::new();
    while let Some(outcome) = stream.blocking_recv() {
        out.push(outcome?);
    }
    assert_eq!(out.len(), n, "every window answered once");
    Ok(out)
}

#[test]
fn two_jobs_at_once_share_one_model_and_equal_their_solo_runs() -> Res {
    let dir = model()?;
    let whisper = Arc::new(backend(dir.path())?);
    let (pcm, chunks) = audio()?;
    let (a, b) = (windows(&chunks, 1), windows(&chunks, 2));
    let solo_a = run(&whisper, &pcm, a.clone())?;
    let solo_b = run(&whisper, &pcm, b.clone())?;
    let together = std::thread::scope(|s| {
        let ja = s.spawn(|| run(&whisper, &pcm, a.clone()).map_err(|e| e.to_string()));
        let jb = s.spawn(|| run(&whisper, &pcm, b.clone()).map_err(|e| e.to_string()));
        (ja.join(), jb.join())
    });
    let (Ok(Ok(ta)), Ok(Ok(tb))) = together else {
        return Err(format!("a concurrent job failed: {together:?}").into());
    };
    for (solo, both) in [(&solo_a, &ta), (&solo_b, &tb)] {
        let segs = |r: &[WindowResult]| r.iter().map(|w| w.segments.clone()).collect::<Vec<_>>();
        assert_eq!(segs(solo), segs(both));
        let indices: Vec<u32> = both.iter().map(|w| w.index).collect();
        assert_eq!(
            indices,
            (0..both.len() as u32).collect::<Vec<_>>(),
            "window order"
        );
        for w in both {
            assert_eq!(w.language.as_ref().map(|l| l.code.as_str()), Some("en"));
        }
    }
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn a_job_with_more_windows_than_the_queue_holds_completes() -> Res {
    let dir = model()?;
    let whisper = backend_queue(dir.path(), 1)?;
    let (pcm, chunks) = audio()?;
    let all = windows(&chunks, 1);
    assert!(all.len() > 1, "{all:?}");
    let reference = backend(dir.path())?;
    let want = run(&reference, &pcm, all.clone())?;
    reference.shutdown(Duration::from_secs(30))?;
    let got = run(&whisper, &pcm, all)?;
    let segs = |r: &[WindowResult]| r.iter().map(|w| w.segments.clone()).collect::<Vec<_>>();
    assert_eq!(segs(&got), segs(&want));
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

/// A spool that counts the reads made on the thread that created it and on any other.
struct Counting {
    inner: Arc<FakePcm>,
    owner: std::thread::ThreadId,
    here: AtomicUsize,
    elsewhere: AtomicUsize,
}

impl PcmRead for Counting {
    fn watermark(&self) -> u64 {
        self.inner.watermark()
    }

    fn is_complete(&self) -> bool {
        self.inner.is_complete()
    }

    fn read_f32(&self, range: std::ops::Range<u64>, out: &mut [f32]) -> Result<(), PcmError> {
        self.inner.read_f32(range, out)
    }

    fn read_s16(&self, range: std::ops::Range<u64>, out: &mut [i16]) -> Result<(), PcmError> {
        let counter = if std::thread::current().id() == self.owner {
            &self.here
        } else {
            &self.elsewhere
        };
        counter.fetch_add(1, Ordering::SeqCst);
        self.inner.read_s16(range, out)
    }
}

#[test]
fn a_shared_spool_is_read_window_by_window_on_the_runner_not_at_submission() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let all = windows(&chunks, 1);
    let want = run(&whisper, &pcm, all.clone())?;
    let spool = Arc::new(Counting {
        inner: Arc::clone(&pcm),
        owner: std::thread::current().id(),
        here: AtomicUsize::new(0),
        elsewhere: AtomicUsize::new(0),
    });
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let n = all.len();
    let (sink, mut stream) = window_channel(n);
    let shared: Arc<dyn PcmRead> = spool.clone();
    whisper.submit_shared(&ctx, shared, &options(), Submission { windows: all, sink })?;
    assert_eq!(
        spool.here.load(Ordering::SeqCst),
        0,
        "nothing read at submission"
    );
    let mut got = Vec::new();
    while let Some(outcome) = stream.blocking_recv() {
        got.push(outcome?);
    }
    let segs = |r: &[WindowResult]| r.iter().map(|w| w.segments.clone()).collect::<Vec<_>>();
    assert_eq!(segs(&got), segs(&want));
    assert_eq!(
        spool.elsewhere.load(Ordering::SeqCst),
        n,
        "one read per span on the runner"
    );
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn detection_answers_one_of_the_models_languages() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let found = whisper.detect(&ctx, PcmSource::Host(&*pcm), &windows(&chunks, 1))?;
    let score = &found[0][0];
    assert!(
        ["en", "de", "fr", "es"].contains(&score.code.as_str()),
        "{score:?}"
    );
    assert!(score.probability > 0.0 && score.probability <= 1.0);
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

#[test]
fn what_the_backend_cannot_serve_is_refused_before_queueing() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let cases = [
        AsrOptions {
            beam: 3,
            ..options()
        },
        AsrOptions {
            language: Some("xx".into()),
            ..options()
        },
        AsrOptions {
            language: None,
            ..options()
        },
        AsrOptions {
            task: Task::Translate,
            ..options()
        },
    ];
    for opts in cases {
        let (sink, _stream) = window_channel(4);
        let work = Submission {
            windows: windows(&chunks, 1),
            sink,
        };
        let refused = whisper.submit(&ctx, PcmSource::Host(&*pcm), &opts, work);
        assert!(
            matches!(refused, Err(AsrError::Unsupported(_))),
            "{opts:?}: {refused:?}"
        );
    }
    let mut late = windows(&chunks, 1);
    late.remove(0);
    let (sink, _stream) = window_channel(4);
    let refused = whisper.submit(
        &ctx,
        PcmSource::Host(&*pcm),
        &options(),
        Submission {
            windows: late,
            sink,
        },
    );
    assert!(matches!(refused, Err(AsrError::Unsupported(_))));
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

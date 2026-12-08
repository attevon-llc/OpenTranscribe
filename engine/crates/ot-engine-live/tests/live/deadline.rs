//! A backend that never answers must not hold a decoder's thread: the window fails at its job's
//! deadline and the job is cancelled so the backend can stop. The same holds for an `auto`
//! session's language identification, which runs as its own window job.

use std::sync::{Arc, Mutex, mpsc};
use std::time::{Duration, Instant};

use ot_engine_asr::testing::{FakeBackend, fake_descriptor, job_ctx_until, word_per_second};
use ot_engine_asr::{
    AsrBackend, AsrCapabilities, AsrError, AsrOptions, Family, LanguageIdentifier, LanguageScore,
    LanguageSet, ModelDescriptor, PcmSource, Submission, WindowPlanner, WindowSink, WindowSpec,
};
use ot_engine_core::{Class, FairnessKey, JobCtx};
use ot_engine_live::asr::backend_windows::JobSource;
use ot_engine_live::asr::decoder::{DecodeRequest, FamilyDecoder};
use ot_engine_live::asr::parakeet::ParakeetDecoder;
use ot_engine_live::asr::whisper::{LanguageLock, WhisperDecoder};
use ot_engine_live::error::LiveError;
use tokio_util::sync::CancellationToken;

/// Accepts every window and keeps its sink open without ever sending: a wedged model call.
struct Stuck {
    inner: FakeBackend,
    descriptor: ModelDescriptor,
    held: Mutex<Vec<(WindowSink, CancellationToken)>>,
}

impl AsrBackend for Stuck {
    fn descriptor(&self) -> &ModelDescriptor {
        &self.descriptor
    }
    fn capabilities(&self) -> &AsrCapabilities {
        self.inner.capabilities()
    }
    fn planner(&self, opts: &AsrOptions) -> Box<dyn WindowPlanner> {
        self.inner.planner(opts)
    }
    fn submit(
        &self,
        ctx: &JobCtx,
        _pcm: PcmSource<'_>,
        _opts: &AsrOptions,
        work: Submission,
    ) -> Result<(), AsrError> {
        self.held
            .lock()
            .unwrap()
            .push((work.sink, ctx.cancel.clone()));
        Ok(())
    }
}

#[test]
fn a_window_the_backend_never_answers_fails_at_its_deadline_and_is_cancelled() {
    let backend = Arc::new(Stuck {
        inner: FakeBackend::new(Arc::new(word_per_second), 8, Duration::ZERO),
        descriptor: ModelDescriptor {
            family: Family::Parakeet,
            languages: LanguageSet::Codes(vec!["en".into()]),
            ..fake_descriptor()
        },
        held: Mutex::default(),
    });
    let jobs: JobSource = Arc::new(|_seconds| {
        job_ctx_until(
            1,
            Class::Live,
            FairnessKey::default(),
            CancellationToken::new(),
            Duration::from_millis(200),
        )
        .map(|(ctx, _permit)| ctx)
        .map_err(|e| LiveError::Failed(format!("{e:?}")))
    });
    let decoder = ParakeetDecoder::new(Arc::clone(&backend) as _, jobs, 4).unwrap();
    let (done, answer) = mpsc::channel();
    let started = Instant::now();
    std::thread::spawn(move || {
        let samples = vec![0_i16; 16_000];
        let out = decoder.decode(&[DecodeRequest {
            session_uuid: "s",
            language: "en",
            samples: &samples,
            prompt: "",
            voiced_s: 1.0,
            alignatt: None,
        }]);
        let _ = done.send(out);
    });
    let out = answer
        .recv_timeout(Duration::from_secs(10))
        .expect("the decoder is still waiting on a backend that never answers");
    assert!(started.elapsed() >= Duration::from_millis(200));
    assert!(out[0].is_err(), "the unanswered window is failed");
    let held = backend.held.lock().unwrap();
    assert!(held[0].1.is_cancelled(), "the backend was told to stop");
}

/// Keeps the identification's job until its deadline, as the native backend does when the card
/// is busy (`recv_timeout` bounded by the job's deadline), then gives up.
#[derive(Default)]
struct SlowIdentifier {
    held: Mutex<Vec<CancellationToken>>,
}

impl LanguageIdentifier for SlowIdentifier {
    fn detect(
        &self,
        ctx: &JobCtx,
        _pcm: PcmSource<'_>,
        _probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
        self.held.lock().unwrap().push(ctx.cancel.clone());
        std::thread::sleep(
            ctx.deadline
                .saturating_duration_since(tokio::time::Instant::now()),
        );
        Err(AsrError::Backend(
            "the language detection did not answer in time".into(),
        ))
    }
}

#[test]
fn an_identification_past_its_deadline_fails_the_window_and_is_cancelled() {
    let backend = Arc::new(FakeBackend::new(
        Arc::new(word_per_second),
        8,
        Duration::ZERO,
    ));
    let identifier = Arc::new(SlowIdentifier::default());
    let jobs: JobSource = Arc::new(|_seconds| {
        job_ctx_until(
            1,
            Class::Live,
            FairnessKey::default(),
            CancellationToken::new(),
            Duration::from_millis(200),
        )
        .map(|(ctx, _permit)| ctx)
        .map_err(|e| LiveError::Failed(format!("{e:?}")))
    });
    let decoder = WhisperDecoder::new(
        backend as Arc<dyn AsrBackend>,
        Arc::clone(&identifier) as Arc<dyn LanguageIdentifier>,
        jobs,
        4,
        LanguageLock::after_voiced(1.0),
    )
    .unwrap();
    let (done, answer) = mpsc::channel();
    let started = Instant::now();
    std::thread::spawn(move || {
        let samples = vec![0_i16; 16_000];
        let out = decoder.decode(&[DecodeRequest {
            session_uuid: "s",
            language: "auto",
            samples: &samples,
            prompt: "",
            voiced_s: 1.0,
            alignatt: None,
        }]);
        let _ = done.send(out);
    });
    let out = answer
        .recv_timeout(Duration::from_secs(10))
        .expect("the decoder is still waiting on the identification");
    assert!(started.elapsed() >= Duration::from_millis(200));
    assert!(
        out[0].is_err(),
        "a window whose language is unknown is failed"
    );
    let held = identifier.held.lock().unwrap();
    assert!(
        held[0].is_cancelled(),
        "the identification's job was told to stop, so the card drops it"
    );
}

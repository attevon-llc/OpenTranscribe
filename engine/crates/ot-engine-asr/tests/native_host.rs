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

use std::path::Path;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_engine_asr::testing::{FakePcm, job_ctx};
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, LanguageIdentifier, PcmError, PcmRead, PcmSource, Submission,
    Task, WindowResult, window_channel,
};
use tokio_util::sync::CancellationToken;

mod native_support;

use native_support::{Res, audio, batcher, descriptor, model, options, run, windows};

fn backend(dir: &Path) -> Res<NativeWhisper> {
    backend_queue(dir, 256)
}

/// The backend with a batcher queue of `max_queue_size` windows per class.
fn backend_queue(dir: &Path, max_queue_size: usize) -> Res<NativeWhisper> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
            decode_capture: false,
        },
        batcher: batcher(max_queue_size),
        budget: Budget::default(),
        residence: NativeResidence::Fixed,
    };
    Ok(NativeWhisper::start(
        descriptor()?,
        &config,
        Arc::new(|_| {}),
    )?)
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

/// A detection whose job was cancelled (a live window that gave up at its deadline) is not
/// queued: the card never runs work nobody waits for.
#[test]
fn a_detection_for_a_cancelled_job_is_refused_before_queueing() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let cancel = CancellationToken::new();
    let (ctx, _permit) = job_ctx(cancel.clone())?;
    cancel.cancel();
    let found = whisper.detect(&ctx, PcmSource::Host(&*pcm), &windows(&chunks, 1));
    assert!(matches!(found, Err(AsrError::Cancelled)), "{found:?}");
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

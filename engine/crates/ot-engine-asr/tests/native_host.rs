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

/// A job opened while its plan grows decodes each window as it comes, holds the results until
/// the seal places the file, then answers every window exactly as one submission of them all.
#[test]
fn an_open_job_handed_its_windows_one_by_one_equals_one_submission() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let all = windows(&chunks, 1);
    assert!(all.len() >= 2, "{all:?}");
    let want = run(&whisper, &pcm, all.clone())?;

    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let (sink, mut stream) = window_channel(all.len());
    let shared: Arc<dyn PcmRead> = pcm.clone();
    let mut job = whisper
        .open(&ctx, shared, &options(), sink)?
        .ok_or("the native backend opens a batch job")?;
    let (last, early) = all.split_last().ok_or("no window")?;
    for w in early {
        job.add(vec![w.clone()])?;
    }
    let held = stream.blocking_recv_until(std::time::Instant::now() + Duration::from_secs(1));
    assert!(
        held.is_err(),
        "nothing reaches the file's timeline before the seal: {held:?}"
    );
    job.seal(vec![last.clone()])?;
    let mut got = Vec::new();
    while let Some(outcome) = stream.blocking_recv() {
        got.push(outcome?);
    }
    let segs = |r: &[WindowResult]| r.iter().map(|w| w.segments.clone()).collect::<Vec<_>>();
    assert_eq!(segs(&got), segs(&want), "every byte of every window");
    let indices: Vec<u32> = got.iter().map(|w| w.index).collect();
    assert_eq!(
        indices,
        (0..all.len() as u32).collect::<Vec<_>>(),
        "in order"
    );
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

/// An open job dropped before its seal (the job failed elsewhere, or its deadline passed) is
/// abandoned: nothing more arrives and its stream ends; a seal without its last window, or a
/// window out of order, is refused.
#[test]
fn an_open_job_dropped_unsealed_ends_its_stream_and_out_of_order_windows_are_refused() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let all = windows(&chunks, 1);
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let shared: Arc<dyn PcmRead> = pcm.clone();

    let (sink, mut stream) = window_channel(all.len());
    let mut job = whisper
        .open(&ctx, Arc::clone(&shared), &options(), sink)?
        .ok_or("opened")?;
    job.add(all[..1].to_vec())?;
    drop(job);
    let ended = stream.blocking_recv_until(std::time::Instant::now() + Duration::from_secs(30));
    assert!(
        matches!(ended, Ok(None)),
        "the stream ends with no result: {ended:?}"
    );
    assert!(
        !ctx.cancel.is_cancelled(),
        "only the open job was abandoned"
    );

    let (sink, _stream) = window_channel(all.len());
    let mut job = whisper
        .open(&ctx, Arc::clone(&shared), &options(), sink)?
        .ok_or("opened")?;
    assert!(matches!(
        job.add(all[1..2].to_vec()),
        Err(AsrError::Unsupported(_))
    ));
    job.add(all[..1].to_vec())?;
    assert!(matches!(
        job.seal(Vec::new()),
        Err(AsrError::Unsupported(_))
    ));

    let live = AsrOptions {
        hallucination_silence_threshold: Some(2.0),
        ..options()
    };
    let (sink, _stream) = window_channel(1);
    assert!(
        whisper.open(&ctx, shared, &live, sink)?.is_none(),
        "the hallucination rule reads the file's length: submitted whole"
    );
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

/// Detection reads its probes up to the one that fills 30 s, so the probes it reads of a
/// growing plan answer as the whole plan does.
#[test]
fn detection_reads_the_probes_up_to_thirty_seconds() -> Res {
    let dir = model()?;
    let whisper = backend(dir.path())?;
    let (pcm, chunks) = audio()?;
    let short = windows(&chunks, 1)[0].clone();
    assert!(short.samples() < 480_000, "{short:?}");
    // A probe of exactly 30 s (a window's longest): the file's speech chunks over and over.
    let mut spans = Vec::new();
    let mut left = 480_000_u64;
    for chunk in chunks.iter().cycle() {
        let take = (chunk.end - chunk.start).min(left);
        spans.push(chunk.start..chunk.start + take);
        left -= take;
        if left == 0 {
            break;
        }
    }
    let long = ot_engine_asr::WindowSpec { index: 0, spans };
    assert_eq!(whisper.probes_read(std::slice::from_ref(&short)), None);
    assert_eq!(whisper.probes_read(std::slice::from_ref(&long)), Some(1));
    let both = vec![long, short];
    assert_eq!(
        whisper.probes_read(&both),
        Some(1),
        "the second is never read"
    );
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let whole = whisper.detect(&ctx, PcmSource::Host(&*pcm), &both)?;
    let first = whisper.detect(&ctx, PcmSource::Host(&*pcm), &both[..1])?;
    assert_eq!(whole, first);
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

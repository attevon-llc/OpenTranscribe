//! Recognition overlapping the VAD scan, over a scan that takes its time block by block and a
//! fake backend that records when each window was submitted: the first window reaches the model
//! before the scan's last block, and the windows, their order and the transcript equal the
//! whole-scan path's (the same fake taking the job only whole). Failures mid-scan fail the job
//! as the whole-scan path does, with no window handed over twice.

use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_asr::testing::{FakeBackend, FakePcm, job_ctx, word_per_second};
use ot_engine_asr::{
    AsrError, Descriptors, LanguageIdentifier, LanguageScore, PcmSource, Segment, WindowSpec, Word,
};
use ot_engine_core::{EngineError, JobCtx};
use ot_engine_proto::v1 as pb;
use ot_engine_vad::testing::ScriptedVad;
use ot_engine_vad::{VadError, VadModel};
use tokio_util::sync::CancellationToken;

use super::super::tests::{Res, ScriptedLid, request};
use super::super::{Decoding, LidSettings, ParakeetModel, Recogniser, Served, Transcript};
use crate::asr::vad::{VadPool, VadSource};
use crate::ingest::JobPcm;

/// 200 s: three blocks of 2,048 frames, one of 106, and the padded tail (five pushes).
const SECONDS: usize = 200;

/// A helper's result.
type Out<T> = Result<T, Box<dyn std::error::Error>>;

/// Each push of the scan, when it ended.
type Pushes = Arc<Mutex<Vec<Instant>>>;

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Speech everywhere, each block taking `pause`; the push numbered `fail_at` fails, and the one
/// numbered `cancel_at` cancels `cancel` (the job) before it answers.
#[derive(Clone, Default)]
struct SlowSpeech {
    pause: Duration,
    pushes: Pushes,
    fail_at: Option<usize>,
    cancel_at: Option<(usize, CancellationToken)>,
}

struct Slow {
    inner: ScriptedVad,
    spec: SlowSpeech,
}

impl VadModel for Slow {
    fn push(&mut self, pcm: &[f32]) -> Result<&[f32], VadError> {
        std::thread::sleep(self.spec.pause);
        let n = lock(&self.spec.pushes).len();
        if let Some((at, cancel)) = &self.spec.cancel_at
            && *at == n
        {
            cancel.cancel();
        }
        if self.spec.fail_at == Some(n) {
            return Err(VadError::Runtime(format!("block {n} failed")));
        }
        lock(&self.spec.pushes).push(Instant::now());
        self.inner.push(pcm)
    }

    fn reset(&mut self) {
        self.inner.reset();
    }
}

impl VadSource for SlowSpeech {
    fn load(&self) -> Result<Box<dyn VadModel>, VadError> {
        Ok(Box::new(Slow {
            inner: ScriptedVad::new(vec![0.9; SECONDS * 16_000 / 512 + 1]),
            spec: self.clone(),
        }))
    }
}

/// A language identifier that reads the first `k` probes, and records when it was asked.
struct FirstProbes {
    inner: Arc<ScriptedLid>,
    k: usize,
    asked: Mutex<Vec<(usize, Instant)>>,
}

impl LanguageIdentifier for FirstProbes {
    fn detect(
        &self,
        ctx: &JobCtx,
        pcm: PcmSource<'_>,
        probes: &[WindowSpec],
    ) -> Result<Vec<Vec<LanguageScore>>, AsrError> {
        lock(&self.asked).push((probes.len(), Instant::now()));
        self.inner.detect(ctx, pcm, probes)
    }

    fn probes_read(&self, probes: &[WindowSpec]) -> Option<usize> {
        (probes.len() >= self.k).then_some(self.k)
    }
}

fn whisper(streams: bool, script: Arc<ot_engine_asr::testing::Script>) -> Out<Arc<FakeBackend>> {
    let descriptor = Descriptors::embedded()?
        .by_engine_id("whisper-large-v3-turbo")?
        .clone();
    let fake = FakeBackend::named(descriptor, script, 64, Duration::ZERO);
    Ok(Arc::new(if streams {
        fake
    } else {
        fake.whole_submissions()
    }))
}

struct Job {
    recogniser: Recogniser,
    whisper: Arc<FakeBackend>,
    pushes: Pushes,
}

fn job(streams: bool, vad: SlowSpeech, lid: Arc<dyn LanguageIdentifier>) -> Out<Job> {
    job_with(streams, vad, lid, Arc::new(word_per_second))
}

fn job_with(
    streams: bool,
    vad: SlowSpeech,
    lid: Arc<dyn LanguageIdentifier>,
    script: Arc<ot_engine_asr::testing::Script>,
) -> Out<Job> {
    let whisper = whisper(streams, script)?;
    let pushes = Arc::clone(&vad.pushes);
    let pool = Arc::new(VadPool::new(Box::new(vad), 1)?);
    Ok(Job {
        recogniser: Recogniser::new(whisper.clone(), lid, pool),
        whisper,
        pushes,
    })
}

fn slow(pause_ms: u64) -> SlowSpeech {
    SlowSpeech {
        pause: Duration::from_millis(pause_ms),
        ..SlowSpeech::default()
    }
}

fn english() -> pb::AsrOptions {
    request(pb::AsrFamily::Whisper, "en", pb::OnUnsupported::Fail)
}

async fn run_job(j: &Job, req: &pb::AsrOptions, ctx: &JobCtx) -> Result<Transcript, EngineError> {
    let pcm: Arc<dyn JobPcm> = Arc::new(FakePcm::complete(vec![0.1; SECONDS * 16_000]));
    let accepted = j.recogniser.accept(req)?;
    j.recogniser
        .run(ctx, pcm, accepted, Decoding::default())
        .await
}

async fn run_fresh(j: &Job, req: &pb::AsrOptions) -> Result<Transcript, EngineError> {
    let (ctx, _permit) =
        job_ctx(CancellationToken::new()).map_err(|e| EngineError::Internal(e.to_string()))?;
    run_job(j, req, &ctx).await
}

/// When the scan's pushes ended: the first block and the last.
fn first_and_last(pushes: &Pushes) -> Out<(Instant, Instant)> {
    let pushes = lock(pushes);
    let (Some(&first), Some(&last)) = (pushes.first(), pushes.last()) else {
        return Err("the scan pushed nothing".into());
    };
    assert_eq!(pushes.len(), 5, "three whole blocks, one short, the tail");
    Ok((first, last))
}

/// The red-then-green test of the overlap: the model gets its first window before the scan's
/// last block, and the transcript is the whole-scan path's, window for window.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_first_window_reaches_the_model_before_the_scan_ends_and_changes_nothing() -> Res {
    let lid = || -> Arc<dyn LanguageIdentifier> { ScriptedLid::new(&[("en", 0.9)]) };
    let streamed = job(true, slow(100), lid())?;
    let got = run_fresh(&streamed, &english()).await?;
    let (_, last_block) = first_and_last(&streamed.pushes)?;
    let submitted = streamed.whisper.submitted_at();
    let first_submit = submitted.first().ok_or("nothing was submitted")?.1;
    assert!(
        first_submit < last_block,
        "the first window was submitted {:?} before the last VAD block ended",
        last_block.duration_since(first_submit)
    );

    let whole = job(false, slow(100), lid())?;
    let want = run_fresh(&whole, &english()).await?;
    let (_, last_block) = first_and_last(&whole.pushes)?;
    let first_whole = whole.whisper.submitted_at().first().ok_or("none")?.1;
    assert!(
        first_whole >= last_block,
        "the whole path waits for the scan"
    );

    assert_eq!(got, want, "every transcript byte");
    let indexes: Vec<u32> = submitted.iter().map(|&(i, _)| i).collect();
    assert_eq!(
        indexes,
        whole.whisper.submitted(),
        "the same windows, in order"
    );
    assert_eq!(
        indexes,
        (0..7).collect::<Vec<u32>>(),
        "each once: 200 s in 30 s windows"
    );
    assert!(
        submitted.windows(2).any(|w| w[0].1 != w[1].1),
        "handed over in more than one batch"
    );
    assert_eq!(streamed.whisper.abandoned(), 0);
    Ok(())
}

/// Detection reads only the first probes, so it runs as soon as they are final; on the same
/// probes, so it answers as on the whole plan.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn language_identification_runs_on_the_first_windows_before_the_scan_ends() -> Res {
    let undecided = request(pb::AsrFamily::Whisper, "", pb::OnUnsupported::Fail);
    let early = Arc::new(FirstProbes {
        inner: ScriptedLid::new(&[("de", 0.9)]),
        k: 1,
        asked: Mutex::default(),
    });
    let streamed = job(true, slow(100), early.clone())?;
    let got = run_fresh(&streamed, &undecided).await?;
    let (_, last_block) = first_and_last(&streamed.pushes)?;
    let asked = lock(&early.asked).clone();
    assert_eq!(asked.len(), 1);
    assert_eq!(asked[0].0, 1, "the one probe it reads");
    assert!(asked[0].1 < last_block, "asked before the scan ended");

    // Today's: every window planned, then detection over all of them.
    let whole_lid = ScriptedLid::new(&[("de", 0.9)]);
    let whole = job(false, slow(100), whole_lid.clone())?;
    let want = run_fresh(&whole, &undecided).await?;
    assert_eq!(whole_lid.calls(), 1);
    assert_eq!(got, want);
    assert_eq!(got.language, "de");
    Ok(())
}

/// The route through the language probe (a Parakeet model is loaded) identifies early too, and
/// a route to Whisper then streams; a detection that needs every window waits for the plan.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_probe_route_identifies_early_and_a_detection_that_reads_everything_waits() -> Res {
    let parakeet = super::super::tests::backend("parakeet-tdt-0_6b-v3")?;
    let with_parakeet = |j: Job| Job {
        recogniser: j.recogniser.with_parakeet(
            vec![ParakeetModel::new(
                parakeet.clone(),
                Served {
                    provider: "ot-engine/scriptrs".into(),
                    model: "parakeet-tdt-0_6b-v3@test".into(),
                },
            )],
            LidSettings::default(),
        ),
        ..j
    };
    let auto = request(pb::AsrFamily::Auto, "", pb::OnUnsupported::Reroute);
    let early = Arc::new(FirstProbes {
        inner: ScriptedLid::new(&[("de", 0.2)]),
        k: 2,
        asked: Mutex::default(),
    });
    let streamed = with_parakeet(job(true, slow(100), early.clone())?);
    let got = run_fresh(&streamed, &auto).await?;
    let (_, last_block) = first_and_last(&streamed.pushes)?;
    let asked = lock(&early.asked).clone();
    assert_eq!(asked.len(), 1);
    assert!(asked[0].0 == 2 && asked[0].1 < last_block, "{asked:?}");
    assert_eq!(got.reason, "lid_low_confidence");

    let reads_all = ScriptedLid::new(&[("de", 0.2)]);
    let whole = with_parakeet(job(true, slow(100), reads_all.clone())?);
    let want = run_fresh(&whole, &auto).await?;
    assert_eq!(got, want);
    assert!(parakeet.submitted().is_empty());
    Ok(())
}

/// A VAD that fails after windows were handed over fails the job with the VAD's error, as the
/// whole path does; the open job is abandoned and no window went over twice.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_vad_error_mid_scan_fails_the_job_as_before() -> Res {
    let failing = |streams| {
        let vad = SlowSpeech {
            fail_at: Some(3),
            ..slow(50)
        };
        job(streams, vad, ScriptedLid::new(&[("en", 0.9)]))
    };
    let streamed = failing(true)?;
    let got = run_fresh(&streamed, &english()).await;
    let whole = failing(false)?;
    let want = run_fresh(&whole, &english()).await;
    assert!(
        matches!(&want, Err(EngineError::Internal(m)) if m.contains("block 3 failed")),
        "{want:?}"
    );
    assert_eq!(got, want);
    let handed = streamed.whisper.submitted();
    assert!(!handed.is_empty(), "windows went over before the error");
    assert_eq!(
        handed,
        (0..handed.len() as u32).collect::<Vec<_>>(),
        "each once"
    );
    assert_eq!(streamed.whisper.abandoned(), 1);
    assert!(whole.whisper.submitted().is_empty());
    Ok(())
}

/// One word whose time runs backwards: the window fails validation.
fn broken_window(window: &WindowSpec) -> Vec<Segment> {
    let mut segments = word_per_second(window);
    if window.index == 0
        && let Some(segment) = segments.first_mut()
    {
        segment.words.push(Word {
            text: " back".into(),
            start_s: 5.0,
            end_s: 1.0,
            probability: 0.9,
        });
    }
    segments
}

/// A window that fails while the scan runs fails the job with its error when the scan
/// succeeds, and with the VAD's when the scan fails too: the VAD's error came first before.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_window_failure_mid_scan_yields_to_a_vad_error() -> Res {
    let lid = || -> Arc<dyn LanguageIdentifier> { ScriptedLid::new(&[("en", 0.9)]) };
    let broken = || -> Arc<ot_engine_asr::testing::Script> { Arc::new(broken_window) };
    let streamed = job_with(true, slow(50), lid(), broken())?;
    let got = run_fresh(&streamed, &english()).await;
    let whole = job_with(false, slow(50), lid(), broken())?;
    let want = run_fresh(&whole, &english()).await;
    assert!(want.is_err(), "{want:?}");
    assert_eq!(got, want);

    let failing = SlowSpeech {
        fail_at: Some(4),
        ..slow(50)
    };
    let streamed = job_with(true, failing, lid(), broken())?;
    let got = run_fresh(&streamed, &english()).await;
    assert!(
        matches!(&got, Err(EngineError::Internal(m)) if m.contains("block 4 failed")),
        "{got:?}"
    );
    assert_eq!(streamed.whisper.abandoned(), 1);
    Ok(())
}

/// A job cancelled mid-scan ends `CANCELLED`, as before, and its open job is abandoned.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_job_cancelled_mid_scan_is_cancelled_and_abandons_its_windows() -> Res {
    for streams in [true, false] {
        let cancel = CancellationToken::new();
        let vad = SlowSpeech {
            cancel_at: Some((2, cancel.clone())),
            ..slow(50)
        };
        let j = job(streams, vad, ScriptedLid::new(&[("en", 0.9)]))?;
        let (ctx, _permit) = job_ctx(cancel)?;
        let got = run_job(&j, &english(), &ctx).await;
        assert!(matches!(got, Err(EngineError::Cancelled)), "{got:?}");
        assert_eq!(j.whisper.abandoned(), usize::from(streams));
    }
    Ok(())
}

/// A job dropped mid-scan (its deadline: the stage's future is dropped) abandons its open job.
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_job_dropped_mid_scan_abandons_its_open_job() -> Res {
    let j = job(true, slow(300), ScriptedLid::new(&[("en", 0.9)]))?;
    let (ctx, _permit) = job_ctx(CancellationToken::new())?;
    let ran = tokio::time::timeout(Duration::from_millis(600), run_job(&j, &english(), &ctx)).await;
    assert!(ran.is_err(), "the scan takes 1.5 s");
    let handed = j.whisper.submitted();
    assert!(!handed.is_empty(), "the first block's windows went over");
    assert_eq!(handed, (0..handed.len() as u32).collect::<Vec<_>>());
    assert_eq!(j.whisper.abandoned(), 1);
    Ok(())
}

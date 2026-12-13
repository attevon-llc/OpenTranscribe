//! The Parakeet backend on a fake scriptrs scheduler: the registry
//! loads one model for every job, the rotation interleaves jobs by slice, the in-flight bounds
//! hold, calibration is applied once and the results pass the word rules.

#![expect(
    clippy::unwrap_used,
    clippy::expect_used,
    reason = "the helpers of a test file assert by panicking, as its tests do"
)]

use std::num::NonZeroU32;
use std::ops::Range;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_asr::parakeet::config::ParakeetConfig;
use ot_engine_asr::parakeet::scheduler::{
    PendingSlice, SchedulerFactory, SliceError, SliceScheduler,
};
use ot_engine_asr::parakeet::words::Token;
use ot_engine_asr::parakeet::{ParakeetBackend, ParakeetDeps};
use ot_engine_asr::testing::{FakePcm, fake_descriptor, job_ctx_for};
use ot_engine_asr::{
    AsrBackend, AsrError, AsrOptions, Family, LanguageSet, ModelDescriptor, PcmSource, Runtime,
    Submission, Tier, WindowOutcome, WindowSpec, WindowStream, window_channel,
};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{Class, FairnessKey};
use ot_engine_gpu::fake::FakeProbe;
use ot_engine_gpu::{
    EvictingGovernor, Lease, LoadError, ModelId, ModelRegistry, ModelState, RegistrySettings,
    Residency, SystemClock, VramBudget,
};
use tokio_util::sync::CancellationToken;

const RATE: u64 = 16_000;
const GIB: u64 = 1 << 30;
const WAIT: Duration = Duration::from_secs(20);

/// One slice the fake scheduler was given: which job (the first sample) and which slice (its
/// length in seconds, one more than its index).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
struct Call {
    job: u32,
    slice: u32,
    /// Submitted to be served ahead of the slices that are not.
    urgent: bool,
    /// The cap on batch launches in force when it was submitted.
    cap: Option<NonZeroU32>,
}

/// A scheduler that records its calls and answers each only when the test says so.
struct FakeScheduler {
    /// Each call with its answer channel, pushed together under one lock: a test that has seen
    /// call `n` can always answer it (two locks let it see the call before its channel).
    recorded: Mutex<Vec<(Call, Sender<Answer>)>>,
    tokens: fn(Call, f64) -> Vec<Token>,
    /// Set when the test is over: every call is failed at once (see [`Self::fail_unanswered`]).
    over: std::sync::atomic::AtomicBool,
    /// The cap on batch launches, as the backend last set it.
    cap: Mutex<Option<NonZeroU32>>,
}

type Answer = Result<Vec<Token>, SliceError>;

struct FakePending(Receiver<Answer>);

impl PendingSlice for FakePending {
    fn wait(self: Box<Self>) -> Result<Vec<Token>, SliceError> {
        self.0
            .recv_timeout(WAIT)
            .unwrap_or_else(|_| Err(SliceError::Failed("the test never answered".into())))
    }
}

impl SliceScheduler for FakeScheduler {
    fn submit(&self, audio: Arc<[f32]>, urgent: bool) -> Result<Box<dyn PendingSlice>, SliceError> {
        #[expect(
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss,
            reason = "the test encodes small integers in samples"
        )]
        let call = Call {
            job: (audio[0] * 100.0).round() as u32,
            slice: (audio.len() as u64 / RATE) as u32 - 1,
            urgent,
            cap: *lock(&self.cap),
        };
        let (tx, rx) = mpsc::channel();
        let mut recorded = lock(&self.recorded);
        if self.over.load(Ordering::SeqCst) {
            let _ = tx.send(Err(SliceError::Failed("the test is over".into())));
        }
        recorded.push((call, tx));
        Ok(Box::new(FakePending(rx)))
    }

    fn cap_batch_launch(&self, windows: Option<NonZeroU32>) {
        *lock(&self.cap) = windows;
    }
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(PoisonError::into_inner)
}

impl FakeScheduler {
    fn calls(&self) -> Vec<Call> {
        lock(&self.recorded).iter().map(|(call, _)| *call).collect()
    }

    /// Answers the `n`th call (in the order they were made) with its tokens.
    fn answer(&self, n: usize) {
        let recorded = lock(&self.recorded);
        let (call, tx) = &recorded[n];
        let tokens = (self.tokens)(*call, f64::from(call.slice + 1));
        tx.send(Ok(tokens)).unwrap();
    }

    fn fail(&self, n: usize, e: SliceError) {
        lock(&self.recorded)[n].1.send(Err(e)).unwrap();
    }

    /// Fails every call still waiting for its answer (an answered call's receiver is gone, so
    /// its send is refused and ignored), and every later call at once, as scriptrs finishes its
    /// in-flight work: the backend's drop runs what is still queued.
    fn fail_unanswered(&self) {
        let recorded = lock(&self.recorded);
        self.over.store(true, Ordering::SeqCst);
        for (_, tx) in recorded.iter() {
            let _ = tx.send(Err(SliceError::Failed("the test is over".into())));
        }
    }

    fn wait_for_calls(&self, n: usize) {
        let deadline = std::time::Instant::now() + WAIT;
        while self.calls().len() < n {
            assert!(
                std::time::Instant::now() < deadline,
                "calls: {:?}",
                self.calls()
            );
            std::thread::sleep(Duration::from_millis(2));
        }
    }
}

struct Factory {
    scheduler: Arc<FakeScheduler>,
    starts: AtomicUsize,
}

impl SchedulerFactory for Factory {
    fn start(&self, _weights: &Lease) -> Result<Arc<dyn SliceScheduler>, LoadError> {
        self.starts.fetch_add(1, Ordering::SeqCst);
        Ok(Arc::clone(&self.scheduler) as Arc<dyn SliceScheduler>)
    }
}

fn token(text: &str, start: f64) -> Token {
    Token {
        text: text.to_owned(),
        start_s: start,
        end_s: start + 0.08,
        confidence: 0.9,
    }
}

/// One word one second into the slice.
fn one_word(_: Call, _len_s: f64) -> Vec<Token> {
    vec![token(" hello", 1.0)]
}

fn descriptor(offset_ms: i32) -> ModelDescriptor {
    ModelDescriptor {
        engine_id: "parakeet-tdt-0_6b-v3".to_owned(),
        family: Family::Parakeet,
        runtimes: vec![Runtime::Scriptrs],
        tier: Tier::Default,
        languages: LanguageSet::Codes(vec!["en".to_owned(), "de".to_owned()]),
        english_only: false,
        timestamp_grid_ms: 80,
        timing_offset_ms: offset_ms,
        ..fake_descriptor()
    }
}

struct Rig {
    backend: ParakeetBackend,
    metrics: Arc<EngineMetrics>,
    scheduler: Arc<FakeScheduler>,
    factory: Arc<Factory>,
    registry: ModelRegistry,
}

/// A test that leaves slices unanswered ends them before the backend drops, which waits for its
/// in-flight work (`ParakeetBackend`'s `Drop`), instead of each waiting out [`WAIT`].
impl Drop for Rig {
    fn drop(&mut self) {
        self.scheduler.fail_unanswered();
    }
}

fn registry() -> ModelRegistry {
    let budget = VramBudget {
        vram_budget_mb: 10_000,
        headroom_mb: 0,
        reserved_external_mb: 0,
        pcm_arena_mb: 0,
    };
    let gov = Arc::new(
        EvictingGovernor::new(budget, Arc::new(FakeProbe::new(64 * GIB, 64 * GIB))).unwrap(),
    );
    ModelRegistry::new(
        gov,
        Arc::new(SystemClock),
        RegistrySettings {
            min_residency: Duration::ZERO,
            load_wait: Duration::from_secs(30),
            load_order: vec![],
        },
    )
}

fn rig_with(
    offset_ms: i32,
    tokens: fn(Call, f64) -> Vec<Token>,
    tune: impl FnOnce(&mut ParakeetConfig),
) -> Rig {
    let registry = registry();
    let scheduler = Arc::new(FakeScheduler {
        recorded: Mutex::default(),
        tokens,
        over: std::sync::atomic::AtomicBool::new(false),
        cap: Mutex::new(None),
    });
    let factory = Arc::new(Factory {
        scheduler: Arc::clone(&scheduler),
        starts: AtomicUsize::new(0),
    });
    let mut config = ParakeetConfig::new("/m".into(), "/s".into(), 1200);
    tune(&mut config);
    let metrics = Arc::new(EngineMetrics::default());
    let backend = ParakeetBackend::start(
        descriptor(offset_ms),
        config,
        ParakeetDeps {
            registry: registry.clone(),
            residency: Residency::Lazy,
            factory: Arc::clone(&factory) as Arc<dyn SchedulerFactory>,
            metrics: Arc::clone(&metrics),
        },
    )
    .unwrap();
    Rig {
        backend,
        metrics,
        scheduler,
        factory,
        registry,
    }
}

fn rig() -> Rig {
    rig_with(0, one_word, |_| {})
}

/// A job's audio: `n` slices of 1, 2, ... seconds laid end to end, every sample `tag / 100`.
fn audio(tag: u32, n: u32) -> (Arc<FakePcm>, Vec<WindowSpec>) {
    let mut at = 0u64;
    let mut windows = Vec::new();
    for i in 0..n {
        let len = u64::from(i + 1) * RATE;
        windows.push(WindowSpec {
            index: i,
            spans: vec![Range {
                start: at,
                end: at + len,
            }],
        });
        at += len;
    }
    #[expect(clippy::cast_possible_truncation, reason = "test sizes")]
    let samples = vec![tag as f32 / 100.0; at as usize];
    (Arc::new(FakePcm::complete(samples)), windows)
}

struct Job {
    stream: WindowStream,
    _permit: ot_engine_core::Permit,
}

fn submit(rig: &Rig, id: u128, tag: u32, n: u32, fairness: u8) -> Job {
    submit_with(rig, (id, tag, n, fairness), CancellationToken::new())
}

/// `shape` is the job's id, its tag, its number of slices and its fairness key.
fn submit_with(rig: &Rig, shape: (u128, u32, u32, u8), cancel: CancellationToken) -> Job {
    submit_to(&rig.backend, shape, cancel)
}

fn submit_to(
    backend: &ParakeetBackend,
    shape: (u128, u32, u32, u8),
    cancel: CancellationToken,
) -> Job {
    submit_as(backend, Class::Bulk, shape, cancel)
}

/// A job of `class` (`Live` for a re-decode window), shaped as [`submit_with`]'s.
fn submit_as(
    backend: &ParakeetBackend,
    class: Class,
    shape: (u128, u32, u32, u8),
    cancel: CancellationToken,
) -> Job {
    let (id, tag, n, fairness) = shape;
    let (ctx, permit) = job_ctx_for(id, class, FairnessKey([fairness; 16]), cancel).unwrap();
    let (pcm, windows) = audio(tag, n);
    let (sink, stream) = window_channel(64);
    backend
        .submit_shared(
            &ctx,
            pcm,
            &AsrOptions::default(),
            Submission { windows, sink },
        )
        .unwrap();
    Job {
        stream,
        _permit: permit,
    }
}

fn next(job: &mut Job) -> WindowOutcome {
    let (tx, rx) = mpsc::channel();
    std::thread::scope(|s| {
        s.spawn(|| {
            let _ = tx.send(job.stream.blocking_recv());
        });
        rx.recv_timeout(WAIT)
            .expect("no window result in time")
            .expect("the window channel closed")
    })
}

#[test]
fn slice_offsets_restore_file_times_and_calibration_is_applied_exactly_once() {
    let plain = rig_with(0, one_word, |_| {});
    let shifted = rig_with(110, one_word, |_| {});
    let mut starts = Vec::new();
    for r in [&plain, &shifted] {
        let mut job = submit(r, 1, 7, 3, 1);
        r.scheduler.wait_for_calls(2);
        for n in 0..3 {
            r.scheduler.wait_for_calls(n + 1);
            r.scheduler.answer(n);
        }
        let mut got = Vec::new();
        for _ in 0..3 {
            got.push(next(&mut job).unwrap());
        }
        got.sort_by_key(|g| g.index);
        // Slice 2 starts at 1 s + 2 s = 3 s of the file; its word is 1 s in.
        starts.push(got[2].segments.as_slice()[0].words[0].start_s);
    }
    assert!((starts[0] - 4.0).abs() < 1e-9, "file time: {}", starts[0]);
    assert!(
        (starts[1] - starts[0] - 0.110).abs() < 1e-9,
        "a 110 ms offset moves words by 110 ms, not 220: {starts:?}"
    );
}

#[test]
fn a_token_past_the_end_of_the_audio_fails_its_window_not_the_job() {
    fn past_end(c: Call, _len_s: f64) -> Vec<Token> {
        if c.slice == 0 {
            vec![token(" late", 30.0)]
        } else {
            one_word(c, 0.0)
        }
    }
    let r = rig_with(0, past_end, |_| {});
    let mut job = submit(&r, 1, 7, 2, 1);
    r.scheduler.wait_for_calls(2);
    r.scheduler.answer(0);
    r.scheduler.answer(1);
    let mut outcomes = [next(&mut job), next(&mut job)];
    outcomes.sort_by_key(|o| o.as_ref().map_or_else(|f| f.index, |w| w.index));
    assert!(matches!(
        outcomes[0].as_ref().unwrap_err().error,
        AsrError::Words(_)
    ));
    assert!(outcomes[1].is_ok());
}

#[test]
fn one_model_instance_serves_concurrent_jobs() {
    let r = rig();
    let mut jobs: Vec<Job> = (1..=3)
        .map(|i| submit(&r, u128::from(i), i, 2, i as u8))
        .collect();
    r.scheduler.wait_for_calls(4);
    assert_eq!(
        r.registry.state(&ModelId::new("parakeet-tdt-0_6b-v3")),
        Some(ModelState::Ready)
    );
    for n in 0..6 {
        r.scheduler.wait_for_calls(n + 1);
        r.scheduler.answer(n);
    }
    for j in &mut jobs {
        next(j).unwrap();
        next(j).unwrap();
    }
    assert_eq!(
        r.factory.starts.load(Ordering::SeqCst),
        1,
        "one load for three jobs"
    );
}

#[test]
fn in_flight_cap_bounds_host_pcm_bytes() {
    // Four in flight over all jobs, two per job: with nothing answered, a job of eight slices
    // has two on the device however many it has.
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 4;
        c.slices_in_flight_per_job = 2;
    });
    let _a = submit(&r, 1, 1, 8, 1);
    r.scheduler.wait_for_calls(2);
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(r.scheduler.calls().len(), 2, "per-job cap");
    let _b = submit(&r, 2, 2, 8, 2);
    r.scheduler.wait_for_calls(4);
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(r.scheduler.calls().len(), 4, "global cap");
    r.scheduler.answer(0);
    r.scheduler.wait_for_calls(5);
}

#[test]
fn four_hour_job_and_thirty_second_job_interleave() {
    // One in flight at a time, one fairness key for both: only the per-job cap lets the short
    // job's slice in before the long job's third.
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 1;
        c.slices_in_flight_per_job = 2;
    });
    let _long = submit(&r, 1, 1, 12, 9);
    r.scheduler.wait_for_calls(1);
    let _short = submit(&r, 2, 2, 1, 9);
    for n in 0..4 {
        r.scheduler.wait_for_calls(n + 1);
        r.scheduler.answer(n);
    }
    r.scheduler.wait_for_calls(4);
    let order = r.scheduler.calls();
    let short_at = order
        .iter()
        .position(|c| c.job == 2)
        .expect("short job dispatched");
    let third_long = order
        .iter()
        .position(|c| c.job == 1 && c.slice == 2)
        .expect("long's third");
    assert!(short_at < third_long, "dispatch order: {order:?}");
}

#[test]
fn fairness_keys_alternate_within_a_class() {
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 1;
        c.slices_in_flight_per_job = 3;
    });
    let _a = submit(&r, 1, 1, 6, 1);
    r.scheduler.wait_for_calls(1);
    let _b = submit(&r, 2, 2, 6, 2);
    for n in 0..7 {
        r.scheduler.wait_for_calls(n + 1);
        r.scheduler.answer(n);
    }
    r.scheduler.wait_for_calls(8);
    let jobs: Vec<u32> = r.scheduler.calls().iter().take(8).map(|c| c.job).collect();
    // After the first slice of A, the queue holds A's and B's slices: the keys take turns.
    let switches = jobs.windows(2).filter(|w| w[0] != w[1]).count();
    assert!(switches >= 5, "jobs did not alternate: {jobs:?}");
}

#[test]
fn cancel_drops_pending_and_stops_the_cursor() {
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 1;
        c.slices_in_flight_per_job = 2;
    });
    let cancel = CancellationToken::new();
    let _job = submit_with(&r, (1, 1, 8, 1), cancel.clone());
    r.scheduler.wait_for_calls(1);
    cancel.cancel();
    r.scheduler.answer(0);
    std::thread::sleep(Duration::from_millis(300));
    assert_eq!(
        r.scheduler.calls().len(),
        1,
        "no slice after the cancel: {:?}",
        r.scheduler.calls()
    );
}

/// RR13 step 5d: a job refused for memory is submitted again by the client under the same id
/// while a slice of the ended run is still on the device. The retry gets its own windows; it
/// used to join the cancelled run's backlog, and its stream closed with no window answered.
#[test]
fn a_retry_of_a_cancelled_job_id_gets_its_own_windows() {
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 1;
        c.slices_in_flight_per_job = 1;
    });
    let first = CancellationToken::new();
    let _ended = submit_with(&r, (7, 1, 3, 1), first.clone());
    r.scheduler.wait_for_calls(1);
    first.cancel();
    let mut retry = submit_with(&r, (7, 2, 2, 1), CancellationToken::new());
    r.scheduler.answer(0);
    r.scheduler.wait_for_calls(2);
    assert_eq!(r.scheduler.calls()[1].job, 2, "{:?}", r.scheduler.calls());
    r.scheduler.answer(1);
    assert_eq!(next(&mut retry).unwrap().index, 0);
    r.scheduler.wait_for_calls(3);
    r.scheduler.answer(2);
    assert_eq!(next(&mut retry).unwrap().index, 1);
}

#[test]
fn a_failed_slice_reports_its_index_and_frees_its_place() {
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 1;
        c.slices_in_flight_per_job = 1;
    });
    let mut job = submit(&r, 1, 1, 2, 1);
    r.scheduler.wait_for_calls(1);
    r.scheduler
        .fail(0, SliceError::Failed("kernel launch".into()));
    let failure = next(&mut job).unwrap_err();
    assert_eq!(failure.index, 0);
    assert!(matches!(failure.error, AsrError::Backend(_)));
    r.scheduler.wait_for_calls(2);
    r.scheduler.answer(1);
    assert_eq!(next(&mut job).unwrap().index, 1);
}

#[test]
fn a_borrowed_reader_and_a_translate_request_are_refused() {
    let r = rig();
    let (ctx, _p) = job_ctx_for(
        1,
        Class::Bulk,
        FairnessKey::default(),
        CancellationToken::new(),
    )
    .unwrap();
    let (pcm, windows) = audio(1, 1);
    let (sink, _stream) = window_channel(4);
    let err = r
        .backend
        .submit(
            &ctx,
            PcmSource::Host(&*pcm),
            &AsrOptions::default(),
            Submission {
                windows: windows.clone(),
                sink: sink.clone(),
            },
        )
        .unwrap_err();
    assert!(matches!(err, AsrError::Unsupported(_)), "{err}");
    let opts = AsrOptions {
        task: ot_engine_asr::Task::Translate,
        ..AsrOptions::default()
    };
    let err = r
        .backend
        .submit_shared(
            &ctx,
            pcm.clone(),
            &opts,
            Submission {
                windows: windows.clone(),
                sink: sink.clone(),
            },
        )
        .unwrap_err();
    assert!(matches!(err, AsrError::Unsupported(_)), "{err}");
    let opts = AsrOptions {
        language: Some("fr".to_owned()),
        ..AsrOptions::default()
    };
    let err = r
        .backend
        .submit_shared(&ctx, pcm, &opts, Submission { windows, sink })
        .unwrap_err();
    assert!(matches!(err, AsrError::Unsupported(_)), "{err}");
}

#[test]
fn shutdown_stops_the_runner_and_the_waiters() {
    let r = rig();
    let mut job = submit(&r, 1, 1, 1, 1);
    r.scheduler.wait_for_calls(1);
    r.scheduler.answer(0);
    next(&mut job).unwrap();
    r.backend.shutdown(Duration::from_secs(10)).unwrap();
}

/// The loaded model, as the registry holds it: the fake scheduler behind a probe that records
/// the thread it is dropped on (the scriptrs model releases its CUDA state when it drops).
struct DropProbe {
    inner: Arc<FakeScheduler>,
    dropped_on: Arc<Mutex<Option<std::thread::ThreadId>>>,
}

impl SliceScheduler for DropProbe {
    fn submit(&self, audio: Arc<[f32]>, urgent: bool) -> Result<Box<dyn PendingSlice>, SliceError> {
        self.inner.submit(audio, urgent)
    }

    fn cap_batch_launch(&self, windows: Option<NonZeroU32>) {
        self.inner.cap_batch_launch(windows);
    }
}

impl Drop for DropProbe {
    fn drop(&mut self) {
        *lock(&self.dropped_on) = Some(std::thread::current().id());
    }
}

struct ProbeFactory {
    inner: Arc<FakeScheduler>,
    dropped_on: Arc<Mutex<Option<std::thread::ThreadId>>>,
}

impl SchedulerFactory for ProbeFactory {
    fn start(&self, _weights: &Lease) -> Result<Arc<dyn SliceScheduler>, LoadError> {
        Ok(Arc::new(DropProbe {
            inner: Arc::clone(&self.inner),
            dropped_on: Arc::clone(&self.dropped_on),
        }))
    }
}

/// Dropping the backend is a deterministic teardown: its runner and waiter threads are joined,
/// so the model (the only registry handle left was the backend's) is dropped on the dropping
/// thread before `drop` returns, not later on a detached thread while the process exits, which
/// is what crashed the `asr_file` example at exit.
#[test]
fn dropping_the_backend_releases_the_model_on_the_dropping_thread() {
    let inner = Arc::new(FakeScheduler {
        recorded: Mutex::default(),
        tokens: one_word,
        over: std::sync::atomic::AtomicBool::new(false),
        cap: Mutex::new(None),
    });
    let dropped_on = Arc::new(Mutex::new(None));
    let backend = ParakeetBackend::start(
        descriptor(0),
        ParakeetConfig::new("/m".into(), "/s".into(), 1200),
        ParakeetDeps {
            registry: registry(),
            residency: Residency::Lazy,
            factory: Arc::new(ProbeFactory {
                inner: Arc::clone(&inner),
                dropped_on: Arc::clone(&dropped_on),
            }),
            metrics: Arc::new(EngineMetrics::default()),
        },
    )
    .unwrap();
    let mut job = submit_to(&backend, (1, 1, 1, 1), CancellationToken::new());
    inner.wait_for_calls(1);
    inner.answer(0);
    next(&mut job).unwrap();
    drop(job);
    assert_eq!(
        *lock(&dropped_on),
        None,
        "the model is loaded while the backend lives"
    );
    drop(backend);
    assert_eq!(*lock(&dropped_on), Some(std::thread::current().id()));
}

fn live(rig: &Rig, id: u128, tag: u32) -> Job {
    submit_as(
        &rig.backend,
        Class::Live,
        (id, tag, 1, 200),
        CancellationToken::new(),
    )
}

/// The calls of the job tagged `tag`.
fn calls_of(r: &Rig, tag: u32) -> usize {
    r.scheduler.calls().iter().filter(|c| c.job == tag).count()
}

/// Waits a little and asserts no new call was made: the bound the test is about holds.
fn settled(r: &Rig, n: usize, why: &str) {
    std::thread::sleep(Duration::from_millis(200));
    assert_eq!(
        r.scheduler.calls().len(),
        n,
        "{why}: {:?}",
        r.scheduler.calls()
    );
}

#[test]
fn a_live_window_is_dispatched_while_batch_holds_every_slot() {
    // Two batch jobs fill the device and queue more behind it; nothing is answered. The live
    // window reaches the scheduler anyway, ahead of the queued batch slices.
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 2;
        c.slices_in_flight_per_job = 2;
    });
    let _a = submit(&r, 1, 1, 8, 1);
    let _b = submit(&r, 2, 2, 8, 2);
    r.scheduler.wait_for_calls(2);
    settled(&r, 2, "batch is at its bound");
    let mut window = live(&r, 3, 50);
    r.scheduler.wait_for_calls(3);
    assert_eq!(r.scheduler.calls()[2].job, 50, "{:?}", r.scheduler.calls());
    r.scheduler.answer(2);
    assert_eq!(next(&mut window).unwrap().index, 0);
    settled(&r, 3, "the answered live window freed no batch slot");
}

#[test]
fn a_live_window_is_submitted_urgent_and_a_batch_slice_is_not() {
    // scriptrs serves its requests oldest first: a live window submitted plainly behind a
    // 600 s batch slice already in the scheduler waits for all of that slice's windows. Only
    // an urgent submission puts it ahead, so every live window must be one and no batch slice.
    let r = rig();
    r.registry.live_gate().set_live_open(true);
    let _batch = submit(&r, 1, 1, 2, 1);
    r.scheduler.wait_for_calls(1);
    let mut window = live(&r, 2, 50);
    r.scheduler.wait_for_calls(2);
    let calls = r.scheduler.calls();
    assert_eq!(
        calls.iter().map(|c| (c.job, c.urgent)).collect::<Vec<_>>(),
        [(1, false), (50, true)],
        "{calls:?}"
    );
    r.scheduler.answer(1);
    assert_eq!(next(&mut window).unwrap().index, 0);
}

#[test]
fn batch_yields_to_live_open_max_batch_slices_while_a_session_is_open() {
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 4;
        c.slices_in_flight_per_job = 2;
        c.live_open_slices_in_flight = 1;
    });
    r.registry.live_gate().set_live_open(true);
    let _a = submit(&r, 1, 1, 8, 1);
    let _b = submit(&r, 2, 2, 8, 2);
    r.scheduler.wait_for_calls(1);
    settled(&r, 1, "one batch slice while a session is open");
    // Live windows keep coming; batch keeps its one slice and is never starved.
    let mut windows: Vec<Job> = (0..3).map(|i| live(&r, 10 + i, 50 + i as u32)).collect();
    r.scheduler.wait_for_calls(4);
    assert_eq!(calls_of(&r, 1) + calls_of(&r, 2), 1);
    r.scheduler.answer(0);
    r.scheduler.wait_for_calls(5);
    assert_eq!(
        calls_of(&r, 1) + calls_of(&r, 2),
        2,
        "the freed batch slot went to batch: {:?}",
        r.scheduler.calls()
    );
    for n in 1..4 {
        r.scheduler.answer(n);
    }
    for w in &mut windows {
        next(w).unwrap();
    }
    settled(&r, 5, "still one batch slice in flight");
    // The session closes: batch grows back to the whole bound.
    r.registry.live_gate().set_live_open(false);
    r.scheduler.wait_for_calls(8);
    settled(&r, 8, "four batch slices with no session open");
}

/// The value of the series `name` (with its labels) in the rendered metrics.
fn series(r: &Rig, name: &str) -> Option<f64> {
    let text = r.metrics.render().unwrap();
    text.lines()
        .find_map(|l| l.strip_prefix(name)?.strip_prefix(' ')?.parse().ok())
}

#[test]
fn each_slice_reports_its_launch_group_and_its_wait() {
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 4;
        c.slices_in_flight_per_job = 2;
    });
    let _a = submit(&r, 1, 1, 2, 1);
    r.scheduler.wait_for_calls(2);
    let mut window = live(&r, 2, 50);
    r.scheduler.wait_for_calls(3);
    r.scheduler.answer(2);
    next(&mut window).unwrap();
    let m = |name: &str, labels: &str| series(&r, &format!("{name}{{{labels}}}"));
    let slice = r#"model="parakeet-tdt-0_6b-v3",op="slice""#;
    // Two batch slices went out alone and beside one other; the live window went out third.
    assert_eq!(m("ot_engine_model_batch_size_count", slice), Some(3.0));
    assert_eq!(m("ot_engine_model_batch_size_sum", slice), Some(6.0));
    assert_eq!(m("ot_engine_model_exec_count_total", slice), Some(3.0));
    assert_eq!(m("ot_engine_model_inference_count_total", slice), Some(3.0));
    let queued = |class: &str| {
        m(
            "ot_engine_model_queue_seconds_count",
            &format!(r#"model="parakeet-tdt-0_6b-v3",class="{class}""#),
        )
    };
    assert_eq!((queued("bulk"), queued("live")), (Some(2.0), Some(1.0)));
}

#[test]
fn batch_launches_are_capped_while_a_session_is_open_and_never_otherwise() {
    // An urgent live window waits for the batch launch on the device, so while a session is open
    // batch launches hold at most `live_open_launch_windows` windows. With no session the cap is
    // never set: batch runs exactly as it did without it.
    let r = rig_with(0, one_word, |c| {
        c.max_slices_in_flight = 4;
        c.slices_in_flight_per_job = 1;
        c.live_open_slices_in_flight = 1;
        c.live_open_launch_windows = 1;
    });
    let one = NonZeroU32::new(1);
    let _a = submit(&r, 1, 1, 4, 1);
    r.scheduler.wait_for_calls(1);
    r.scheduler.answer(0);
    r.scheduler.wait_for_calls(2);
    let before: Vec<_> = r.scheduler.calls().iter().map(|c| c.cap).collect();
    assert_eq!(before, [None, None], "no session, no cap");

    r.registry.live_gate().set_live_open(true);
    let mut window = live(&r, 2, 50);
    r.scheduler.wait_for_calls(3);
    r.scheduler.answer(1);
    r.scheduler.wait_for_calls(4);
    let open: Vec<_> = r.scheduler.calls()[2..]
        .iter()
        .map(|c| (c.job, c.cap))
        .collect();
    assert_eq!(
        open,
        [(50, one), (1, one)],
        "the cap is set before the live window and holds for batch while the session is open"
    );
    r.scheduler.answer(2);
    next(&mut window).unwrap();

    r.registry.live_gate().set_live_open(false);
    r.scheduler.answer(3);
    r.scheduler.wait_for_calls(5);
    assert_eq!(
        r.scheduler.calls()[4].cap,
        None,
        "the session closed: the next batch slice lifts the cap: {:?}",
        r.scheduler.calls()
    );
}

//! The job registry: reattach, replay, TTL, cancel, deferred release, faults, deadline,
//! progress, forget and drain.

use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::dag::Pipeline;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::registry::{
    Forgettable, JobEvent, JobRegistry, RegistryConfig, RegistryDeps, Subscription, Terminal,
};
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, EngineError, FairnessKey, JobCtx, JobId,
    JobSpec, QueueConfig, Readiness, RejectReason, Stage, StageError, StageName,
};
use tokio::sync::{Semaphore, oneshot};

/// What one job asks the fake stage to do.
#[derive(Debug, Clone, Copy)]
enum Work {
    /// Return at once.
    Quick,
    /// Wait for a gate permit.
    Gated,
    /// Sleep this long.
    Sleep(Duration),
    /// Hand the job to an uninterruptible "GPU unit" that waits for the gate.
    Unit,
    /// Correct the duration, report progress, then wait for the gate.
    CorrectAndReport(f64),
    /// Fail with a retry-later answer (a model that could not get its device memory).
    Refused,
    /// Fail with an answer no retry changes.
    Invalid,
}

struct Fake {
    runs: Arc<AtomicUsize>,
    gate: Arc<Semaphore>,
}

async fn wait(gate: &Semaphore) {
    if let Ok(p) = gate.acquire().await {
        p.forget();
    }
}

impl Stage for Fake {
    type In = Work;
    type Out = String;

    fn name(&self) -> StageName {
        StageName::Diarization
    }

    async fn run(&self, ctx: &JobCtx, input: Work) -> Result<String, StageError> {
        self.runs.fetch_add(1, Ordering::SeqCst);
        match input {
            Work::Quick => {}
            Work::Gated => wait(&self.gate).await,
            Work::Sleep(d) => tokio::time::sleep(d).await,
            Work::Unit => {
                let hold = ctx.defer_release();
                let gate = Arc::clone(&self.gate);
                let (tx, rx) = oneshot::channel();
                tokio::spawn(async move {
                    wait(&gate).await;
                    drop(hold);
                    let _ = tx.send(());
                });
                let _ = rx.await;
            }
            Work::CorrectAndReport(actual) => {
                ctx.correct_duration(AudioSeconds(actual));
                ctx.progress.report(StageName::Diarization, 0.5);
                wait(&self.gate).await;
            }
            Work::Refused => {
                return Err(EngineError::ResourceExhausted {
                    reason: RejectReason::DeviceBytes,
                    retry_after: Duration::from_secs(5),
                });
            }
            Work::Invalid => {
                return Err(EngineError::InvalidArgument(ot_engine_core::UserMessage(
                    "unreadable".into(),
                )));
            }
        }
        Ok(format!("done {}", ctx.id))
    }
}

struct Harness {
    reg: JobRegistry<Work, String>,
    adm: Admission,
    readiness: Readiness,
    runs: Arc<AtomicUsize>,
    gate: Arc<Semaphore>,
}

struct Spool(Arc<AtomicUsize>);
impl Forgettable for Spool {
    fn forget(&self, _file_ref: uuid::Uuid) -> u32 {
        self.0.fetch_add(1, Ordering::SeqCst);
        2
    }

    fn held(&self, _file_ref: uuid::Uuid) -> u32 {
        2
    }
}

fn harness_with(max_queue: usize, workers: usize, ttl: Duration, cache: usize) -> Harness {
    let readiness = Readiness::new();
    readiness.set_ready();
    let metrics = Arc::new(EngineMetrics::default());
    let adm = Admission::new(
        AdmissionLimits {
            max_audio_seconds_in_flight: 1000.0,
            unknown_duration_s: 100.0,
        },
        readiness.clone(),
        Arc::new(NoDeviceArena),
        Arc::clone(&metrics),
    );
    let runs = Arc::new(AtomicUsize::new(0));
    let gate = Arc::new(Semaphore::new(0));
    let stage = Fake {
        runs: Arc::clone(&runs),
        gate: Arc::clone(&gate),
    };
    let pipeline = Pipeline::builder(Arc::clone(&metrics), stage, workers, 1).finish(1);
    let reg = JobRegistry::start(
        RegistryConfig {
            queue: QueueConfig::new(max_queue, 0.05),
            result_ttl: ttl,
            result_cache_max: cache,
            sweep_interval: Duration::from_secs(1),
        },
        RegistryDeps {
            admission: adm.clone(),
            readiness: readiness.clone(),
            metrics,
            forgetters: vec![Arc::new(Spool(Arc::new(AtomicUsize::new(0))))],
        },
        pipeline,
    );
    Harness {
        reg,
        adm,
        readiness,
        runs,
        gate,
    }
}

fn harness() -> Harness {
    harness_with(8, 1, Duration::from_secs(600), 3)
}

fn spec(id: JobId, seconds: f64) -> JobSpec {
    JobSpec {
        id,
        file_ref: uuid::Uuid::from_u128(7),
        class: Class::Bulk,
        fairness: FairnessKey::default(),
        declared_duration: Some(AudioSeconds(seconds)),
        deadline: Duration::from_secs(3600),
        device_bytes: 0,
    }
}

fn new_id() -> JobId {
    JobId(uuid::Uuid::new_v4())
}

async fn settle() {
    for _ in 0..50 {
        tokio::task::yield_now().await;
    }
}

/// Every event until the terminal one.
async fn collect(mut sub: Subscription<String>) -> Vec<JobEvent<String>> {
    let mut out = Vec::new();
    while let Some(e) = sub.next().await {
        out.push(e);
    }
    out
}

fn result_of(events: &[JobEvent<String>]) -> Option<String> {
    match events.last() {
        Some(JobEvent::Terminal(Terminal::Result(r))) => Some((**r).clone()),
        _ => None,
    }
}

#[tokio::test(start_paused = true)]
async fn reattach_returns_the_same_stream() {
    let h = harness();
    let id = new_id();
    let first = h.reg.submit(spec(id, 10.0), Work::Gated).unwrap();
    settle().await;
    let second = h.reg.submit(spec(id, 10.0), Work::Gated).unwrap();
    let (a, b, ()) = tokio::join!(collect(first), collect(second), async {
        settle().await;
        h.gate.add_permits(1);
    });
    assert!(matches!(
        a[0],
        JobEvent::Accepted {
            reattached: false,
            ..
        }
    ));
    assert!(matches!(
        b[0],
        JobEvent::Accepted {
            reattached: true,
            ..
        }
    ));
    assert_eq!(result_of(&a), Some(format!("done {id}")));
    assert_eq!(result_of(&a), result_of(&b));
    assert_eq!(h.runs.load(Ordering::SeqCst), 1, "exactly one job ran");
}

#[tokio::test(start_paused = true)]
async fn reattach_after_finish_replays_the_result() {
    let h = harness();
    let id = new_id();
    let events = collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    let replay = collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    assert_eq!(replay.len(), 1, "only the stored terminal event");
    assert_eq!(result_of(&replay), result_of(&events));
    assert_eq!(h.runs.load(Ordering::SeqCst), 1);
    assert!(matches!(
        h.reg.peek(id),
        Some(JobEvent::Terminal(Terminal::Result(_)))
    ));
}

fn error_of(events: &[JobEvent<String>]) -> Option<EngineError> {
    match events.last() {
        Some(JobEvent::Terminal(Terminal::Error(e))) => Some(e.clone()),
        _ => None,
    }
}

/// The client retries a retry-later failure with the same job id (the Celery task id). A replay
/// of the stored failure would answer every retry with it until `result_ttl` (the R6a run: 660
/// refusals in 3 h and no job admitted): the retry runs the job again.
#[tokio::test(start_paused = true)]
async fn a_retryable_failure_is_run_again_on_resubmit_not_replayed() {
    let h = harness();
    let id = new_id();
    let refused = collect(h.reg.submit(spec(id, 10.0), Work::Refused).unwrap()).await;
    assert!(
        error_of(&refused).is_some_and(|e| e.retryable()),
        "{refused:?}"
    );
    let retried = collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    assert!(
        matches!(
            retried[0],
            JobEvent::Accepted {
                reattached: false,
                ..
            }
        ),
        "{retried:?}"
    );
    assert_eq!(result_of(&retried), Some(format!("done {id}")));
    assert_eq!(h.runs.load(Ordering::SeqCst), 2, "the retry ran the job");
    // The rerun's result is the one stored, once.
    let replay = collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    assert_eq!(result_of(&replay), Some(format!("done {id}")));
    assert_eq!(h.runs.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn a_failure_no_retry_changes_is_replayed() {
    let h = harness();
    let id = new_id();
    let failed = collect(h.reg.submit(spec(id, 10.0), Work::Invalid).unwrap()).await;
    let replay = collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    assert_eq!(replay.len(), 1, "only the stored terminal event");
    assert_eq!(error_of(&replay), error_of(&failed));
    assert!(error_of(&replay).is_some_and(|e| !e.retryable()));
    assert_eq!(h.runs.load(Ordering::SeqCst), 1);
}

#[tokio::test(start_paused = true)]
async fn result_expires_after_ttl() {
    let h = harness_with(8, 1, Duration::from_secs(10), 3);
    let id = new_id();
    collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    tokio::time::advance(Duration::from_secs(5)).await;
    settle().await;
    assert!(h.reg.peek(id).is_some());
    tokio::time::advance(Duration::from_secs(6)).await;
    settle().await;
    assert!(h.reg.peek(id).is_none(), "swept after the TTL");
    // Resubmitting after expiry runs the job again.
    collect(h.reg.submit(spec(id, 10.0), Work::Quick).unwrap()).await;
    assert_eq!(h.runs.load(Ordering::SeqCst), 2);
}

#[tokio::test(start_paused = true)]
async fn the_result_cache_keeps_the_newest_entries() {
    let h = harness();
    let ids: Vec<JobId> = (0..5).map(|_| new_id()).collect();
    for id in &ids {
        collect(h.reg.submit(spec(*id, 1.0), Work::Quick).unwrap()).await;
    }
    assert!(h.reg.peek(ids[0]).is_none());
    assert!(h.reg.peek(ids[1]).is_none());
    assert!(h.reg.peek(ids[4]).is_some());
}

#[tokio::test(start_paused = true)]
async fn cancel_releases_admission() {
    let h = harness();
    // The first job occupies the single worker; the second waits in the queue.
    let running = h.reg.submit(spec(new_id(), 10.0), Work::Gated).unwrap();
    let queued_id = new_id();
    let queued = h.reg.submit(spec(queued_id, 20.0), Work::Gated).unwrap();
    settle().await;
    // Head edge (1) holds one; the dispatcher may hold a popped one; push a third to be sure
    // something is queued.
    let third_id = new_id();
    let third = h.reg.submit(spec(third_id, 40.0), Work::Gated).unwrap();
    settle().await;
    assert!((h.adm.snapshot().inflight_audio_s - 70.0).abs() < 1e-9);
    assert_eq!(h.reg.queue_depth(Class::Bulk), 1);
    assert!(h.reg.cancel(third_id));
    let events = collect(third).await;
    assert!(matches!(
        events.last(),
        Some(JobEvent::Terminal(Terminal::Cancelled))
    ));
    settle().await;
    assert_eq!(
        h.reg.queue_depth(Class::Bulk),
        0,
        "a queued job leaves the queue at once"
    );
    assert!((h.adm.snapshot().inflight_audio_s - 30.0).abs() < 1e-9);
    assert!(h.reg.cancel(queued_id));
    assert!(matches!(
        collect(queued).await.last(),
        Some(JobEvent::Terminal(Terminal::Cancelled))
    ));
    h.gate.add_permits(10);
    assert!(result_of(&collect(running).await).is_some());
    settle().await;
    assert!(h.adm.snapshot().inflight_audio_s.abs() < 1e-9);
    assert!(!h.reg.cancel(new_id()), "an unknown job is not found");
}

#[tokio::test(start_paused = true)]
async fn cancel_inside_an_uninterruptible_unit_defers_the_release() {
    let h = harness();
    let id = new_id();
    let sub = h.reg.submit(spec(id, 40.0), Work::Unit).unwrap();
    settle().await;
    assert_eq!(h.runs.load(Ordering::SeqCst), 1);
    h.reg.cancel(id);
    let events = collect(sub).await;
    assert!(matches!(
        events.last(),
        Some(JobEvent::Terminal(Terminal::Cancelled))
    ));
    settle().await;
    let snap = h.adm.snapshot();
    assert!(
        (snap.inflight_audio_s - 40.0).abs() < 1e-9,
        "the unit still holds the budget"
    );
    assert!((snap.deferred_audio_s - 40.0).abs() < 1e-9);
    h.gate.add_permits(1);
    settle().await;
    let snap = h.adm.snapshot();
    assert!(snap.inflight_audio_s.abs() < 1e-9);
    assert!(snap.deferred_audio_s.abs() < 1e-9);
}

#[tokio::test(start_paused = true)]
async fn duration_correction_and_progress_reach_admission_and_subscribers() {
    let h = harness();
    let mut sub = h
        .reg
        .submit(spec(new_id(), 100.0), Work::CorrectAndReport(12.5))
        .unwrap();
    assert!(matches!(sub.next().await, Some(JobEvent::Accepted { .. })));
    match sub.next().await {
        Some(JobEvent::Progress(p)) => {
            assert_eq!(p.stage, StageName::Diarization);
            assert!((p.fraction - 0.5).abs() < f32::EPSILON);
        }
        other => panic!("expected progress, got {other:?}"),
    }
    assert!((h.adm.snapshot().inflight_audio_s - 12.5).abs() < 1e-9);
    h.gate.add_permits(1);
    assert!(matches!(
        sub.next().await,
        Some(JobEvent::Terminal(Terminal::Result(_)))
    ));
    assert!(sub.next().await.is_none());
}

#[tokio::test(start_paused = true)]
async fn fault_latch_fails_inflight_and_stops_admission() {
    let h = harness();
    let sub = h.reg.submit(spec(new_id(), 10.0), Work::Gated).unwrap();
    settle().await;
    h.readiness.fault_latch().trip("cuda: illegal address");
    let events = collect(sub).await;
    assert!(
        matches!(events.last(), Some(JobEvent::Terminal(Terminal::Error(EngineError::Unavailable(m)))) if m.contains("illegal address")),
        "{events:?}"
    );
    let refused = h
        .reg
        .submit(spec(new_id(), 1.0), Work::Quick)
        .err()
        .unwrap();
    assert!(matches!(refused, EngineError::Unavailable(_)));
}

#[tokio::test(start_paused = true)]
async fn a_job_past_its_deadline_ends_with_deadline_exceeded() {
    let h = harness();
    let mut s = spec(new_id(), 10.0);
    s.deadline = Duration::from_secs(30);
    let sub = h
        .reg
        .submit(s, Work::Sleep(Duration::from_secs(120)))
        .unwrap();
    let events = collect(sub).await;
    assert!(matches!(
        events.last(),
        Some(JobEvent::Terminal(Terminal::Error(
            EngineError::DeadlineExceeded
        )))
    ));
}

#[tokio::test(start_paused = true)]
async fn a_full_queue_is_resource_exhausted() {
    let h = harness_with(1, 1, Duration::from_secs(600), 3);
    let mut subs = Vec::new();
    let mut refused = None;
    for _ in 0..6 {
        match h.reg.submit(spec(new_id(), 1.0), Work::Gated) {
            Ok(s) => subs.push(s),
            Err(e) => {
                refused = Some(e);
                break;
            }
        }
        settle().await;
    }
    assert!(matches!(
        refused,
        Some(EngineError::ResourceExhausted {
            reason: RejectReason::QueueFull,
            ..
        })
    ));
}

#[tokio::test(start_paused = true)]
async fn forget_drops_the_results_of_one_file() {
    let h = harness();
    let id = new_id();
    collect(h.reg.submit(spec(id, 1.0), Work::Quick).unwrap()).await;
    let mut other = spec(new_id(), 1.0);
    other.file_ref = uuid::Uuid::from_u128(8);
    let other_id = other.id;
    collect(h.reg.submit(other, Work::Quick).unwrap()).await;
    let report = h.reg.forget(uuid::Uuid::from_u128(7));
    assert_eq!(report.results_dropped, 1);
    assert_eq!(report.files_removed, 2);
    assert!(h.reg.peek(id).is_none());
    assert!(h.reg.peek(other_id).is_some());
}

#[tokio::test(start_paused = true)]
async fn holdings_counts_what_forget_would_drop_and_removes_nothing() {
    let h = harness();
    let file: std::collections::HashSet<_> = [uuid::Uuid::from_u128(7)].into();
    let other: std::collections::HashSet<_> = [uuid::Uuid::from_u128(8)].into();
    collect(h.reg.submit(spec(new_id(), 1.0), Work::Quick).unwrap()).await;
    let running = h.reg.submit(spec(new_id(), 1.0), Work::Gated).unwrap();
    settle().await;
    let held = h.reg.holdings(&file);
    assert_eq!(
        (held.results_held, held.files_held, held.jobs_running),
        (1, 2, 1)
    );
    assert_eq!(h.reg.holdings(&file), held, "asking twice changes nothing");
    assert_eq!(h.reg.holdings(&other).results_held, 0);
    assert_eq!(h.reg.holdings(&other).jobs_running, 0);
    let forgot = h.reg.forget(uuid::Uuid::from_u128(7));
    assert_eq!(forgot.results_dropped, held.results_held);
    assert_eq!(forgot.files_removed, held.files_held);
    let after = h.reg.holdings(&file);
    assert_eq!((after.results_held, after.jobs_running), (0, 1));
    h.gate.add_permits(1);
    collect(running).await;
}

#[tokio::test(start_paused = true)]
async fn drain_finishes_short_jobs_and_ends_long_ones() {
    let h = harness_with(8, 2, Duration::from_secs(600), 3);
    let short = h
        .reg
        .submit(spec(new_id(), 1.0), Work::Sleep(Duration::from_secs(5)))
        .unwrap();
    let long = h
        .reg
        .submit(spec(new_id(), 1.0), Work::Sleep(Duration::from_secs(500)))
        .unwrap();
    settle().await;
    h.readiness.start_draining();
    let start = tokio::time::Instant::now();
    let (report, short, long) = tokio::join!(
        h.reg.drain(Duration::from_secs(25)),
        collect(short),
        collect(long)
    );
    assert!(start.elapsed() < Duration::from_secs(26));
    assert_eq!(report.aborted, 1);
    assert!(result_of(&short).is_some());
    assert!(matches!(
        long.last(),
        Some(JobEvent::Terminal(Terminal::Error(
            EngineError::Unavailable(_)
        )))
    ));
    h.reg.shutdown().await;
}

/// Many jobs finishing while many clients attach: every subscription gets exactly one
/// terminal event and it is the job's result (the attach-versus-finish race).
#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn attach_racing_finish_always_sees_one_terminal() {
    let h = Arc::new(harness_with(256, 4, Duration::from_secs(600), 1024));
    let mut tasks = tokio::task::JoinSet::new();
    for _ in 0..64 {
        let id = new_id();
        let first = h.reg.submit(spec(id, 1.0), Work::Quick).unwrap();
        tasks.spawn(async move { (id, collect(first).await) });
        for _ in 0..4 {
            let h = Arc::clone(&h);
            tasks.spawn(async move {
                tokio::task::yield_now().await;
                let sub = h.reg.submit(spec(id, 1.0), Work::Quick).unwrap();
                (id, collect(sub).await)
            });
        }
    }
    while let Some(r) = tasks.join_next().await {
        let (id, events) = r.unwrap();
        let terminals = events
            .iter()
            .filter(|e| matches!(e, JobEvent::Terminal(_)))
            .count();
        assert_eq!(terminals, 1);
        assert_eq!(result_of(&events), Some(format!("done {id}")));
    }
    assert_eq!(h.runs.load(Ordering::SeqCst), 64);
}

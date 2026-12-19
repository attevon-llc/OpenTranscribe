//! The model runner and its stages on the scripted backend: one weight copy, class order,
//! overlap of clustering with the next unit, isolation, cancellation, coalescing, device
//! faults, and `EmbedStage`'s pooling, skips and bounds.

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::{EngineMetrics, ModelClassLabels, ModelLabel};
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, EngineError, FairnessKey, FaultLatch, JobCtx,
    JobId, JobSpec, Permit, Readiness, ReadyState, Stage,
};
use ot_engine_diar::embed::WindowRule;
use ot_engine_diar::fake::{FakeBackend, FakeLog, FakeScript};
use ot_engine_diar::gender::Probabilities;
use ot_engine_diar::{
    DiarError, DiarOptions, DiarRequest, EmbedItemSpec, EmbedJob, EmbedStage, GenderClassifier,
    GenderError, GenderPolicy, HostPcm, Runner, RunnerConfig, RunnerHandle, Skip, SpeakerGender,
};
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

struct Harness {
    runner: Option<Runner>,
    handle: RunnerHandle,
    log: Arc<FakeLog>,
    metrics: Arc<EngineMetrics>,
    admission: Admission,
    readiness: Readiness,
}

fn config() -> RunnerConfig {
    RunnerConfig {
        diar_queue_size: 8,
        embed_queue_size: 16,
        max_files_per_unit: 1,
        max_windows_per_unit: 32,
        diar_queue_delay: Duration::ZERO,
        embed_queue_delay: Duration::ZERO,
        finish_workers: 2,
        finish_capacity: 4,
        backfill_min_share: 0.0,
        live_reserve: Duration::ZERO,
        live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
    }
}

impl Harness {
    fn new(script: FakeScript, cfg: RunnerConfig) -> Self {
        let log = FakeLog::new();
        let metrics = Arc::new(EngineMetrics::default());
        let readiness = Readiness::new();
        readiness.set_ready();
        let runner = Runner::spawn(
            FakeBackend::new(script, Arc::clone(&log)),
            cfg,
            Arc::clone(&metrics),
            readiness.fault_latch(),
            tokio::runtime::Handle::current(),
        )
        .unwrap();
        let admission = Admission::new(
            AdmissionLimits {
                max_audio_seconds_in_flight: 100_000.0,
                unknown_duration_s: 3600.0,
            },
            readiness.clone(),
            Arc::new(NoDeviceArena),
            Arc::clone(&metrics),
        );
        Self {
            handle: runner.handle(),
            runner: Some(runner),
            log,
            metrics,
            admission,
            readiness,
        }
    }

    fn latch(&self) -> FaultLatch {
        self.readiness.fault_latch()
    }

    /// An admitted job's context, its permit and its cancellation token.
    fn job(&self, class: Class, key: u8, seconds: f64) -> (JobCtx, Permit, CancellationToken) {
        let spec = JobSpec {
            id: JobId(uuid::Uuid::new_v4()),
            file_ref: uuid::Uuid::new_v4(),
            class,
            fairness: FairnessKey([key; 16]),
            declared_duration: Some(AudioSeconds(seconds)),
            deadline: Duration::from_secs(3600),
            device_bytes: 0,
        };
        let permit = self.admission.try_admit(&spec).unwrap();
        let cancel = CancellationToken::new();
        let (ctx, _rx) = JobCtx::new(
            &spec,
            &permit,
            cancel.clone(),
            Instant::now() + Duration::from_secs(3600),
        );
        (ctx, permit, cancel)
    }

    async fn stop(mut self) {
        if let Some(r) = self.runner.take() {
            r.shutdown().await;
        }
    }
}

/// Silence of `seconds` at 16 kHz.
fn audio(seconds: f64) -> Arc<dyn HostPcm> {
    Arc::new(vec![0.0_f32; (seconds * 16_000.0) as usize])
}

/// Polls `check` until it holds or two seconds pass.
async fn eventually(mut check: impl FnMut() -> bool) -> bool {
    for _ in 0..200 {
        if check() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(10)).await;
    }
    false
}

fn request(id: &str, seconds: f64) -> DiarRequest {
    DiarRequest {
        audio: audio(seconds),
        file_id: id.to_owned(),
        opts: DiarOptions::default(),
    }
}

fn pos(events: &[String], what: &str) -> usize {
    events
        .iter()
        .position(|e| e == what)
        .ok_or_else(|| format!("{what} not in {events:?}"))
        .unwrap()
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn one_weight_copy_serves_diarization_and_embed() {
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Interactive, 1, 10.0);
    let d = h.handle.diarize(&ctx, request("a", 10.0)).await.unwrap();
    assert_eq!(d.exclusive.len(), 2);
    let v = h.handle.embed(&ctx, vec![vec![3.0; 1000]]).await.unwrap();
    assert_eq!(v.len(), 1);
    assert_eq!(h.log.loads.load(std::sync::atomic::Ordering::SeqCst), 1);
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn units_respect_class_and_fairness() {
    let script = FakeScript {
        infer_delay: Duration::from_millis(150),
        ..FakeScript::default()
    };
    let h = Harness::new(script, config());
    let mut joins = Vec::new();
    for name in ["bulk1", "bulk2", "bulk3"] {
        let (ctx, p, c) = h.job(Class::Bulk, 1, 10.0);
        let handle = h.handle.clone();
        joins.push(tokio::spawn(async move {
            let _keep = (p, c);
            handle.diarize(&ctx, request(name, 10.0)).await
        }));
        // bulk1 is on the GPU before the others queue behind it.
        assert!(eventually(|| !h.log.events().is_empty() || name != "bulk1").await);
    }
    let bulk_pending = || {
        h.metrics
            .model_pending
            .get_or_create(&ModelClassLabels {
                model: ModelLabel::SpeakrsCommunity1,
                class: Class::Bulk,
            })
            .get()
    };
    assert!(
        eventually(|| bulk_pending() == 2).await,
        "both queued behind bulk1"
    );
    let (ictx, _ip, _ic) = h.job(Class::Interactive, 2, 1.0);
    let vectors = h.handle.embed(&ictx, vec![vec![1.0; 800]]).await.unwrap();
    assert!(vectors[0].is_ok());
    for j in joins {
        j.await.unwrap().unwrap();
    }
    let ev = h.log.events();
    let embed = pos(&ev, "embed:1");
    assert!(
        embed > pos(&ev, "infer:bulk1"),
        "the unit in flight finishes first: {ev:?}"
    );
    assert!(
        embed < pos(&ev, "infer:bulk2"),
        "interactive beats queued bulk: {ev:?}"
    );
    assert!(embed < pos(&ev, "infer:bulk3"), "{ev:?}");
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn clustering_overlaps_the_next_unit() {
    let script = FakeScript {
        infer_delay: Duration::from_millis(20),
        finish_delay: Duration::from_millis(300),
        ..FakeScript::default()
    };
    let h = Harness::new(script, config());
    let (c1, _p1, _k1) = h.job(Class::Bulk, 1, 10.0);
    let (c2, _p2, _k2) = h.job(Class::Bulk, 2, 10.0);
    let (a, b) = tokio::join!(
        h.handle.diarize(&c1, request("first", 10.0)),
        h.handle.diarize(&c2, request("second", 10.0)),
    );
    a.unwrap();
    b.unwrap();
    let ev = h.log.events();
    assert!(
        pos(&ev, "infer:second") < pos(&ev, "finish_end:first"),
        "the second file's GPU work starts before the first file's clustering ends: {ev:?}"
    );
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn multi_file_unit_isolates_a_failure() {
    let script = FakeScript {
        bad_file: Some("bad".into()),
        infer_delay: Duration::from_millis(100),
        ..FakeScript::default()
    };
    let mut cfg = config();
    cfg.max_files_per_unit = 3;
    let h = Harness::new(script, cfg);
    // A first file keeps the runner busy so the other three queue up and form one unit.
    let (c0, _p0, _k0) = h.job(Class::Bulk, 1, 5.0);
    let first = {
        let handle = h.handle.clone();
        tokio::spawn(async move { handle.diarize(&c0, request("warm", 5.0)).await })
    };
    assert!(eventually(|| !h.log.events().is_empty()).await);
    let mut jobs = Vec::new();
    for name in ["ok1", "bad", "ok2"] {
        let (ctx, p, k) = h.job(Class::Bulk, 1, 5.0);
        let handle = h.handle.clone();
        jobs.push(tokio::spawn(async move {
            let _keep = (p, k);
            handle.diarize(&ctx, request(name, 5.0)).await
        }));
    }
    first.await.unwrap().unwrap();
    let results: Vec<_> = futures_util::future::join_all(jobs).await;
    assert!(results[0].as_ref().unwrap().is_ok());
    assert!(results[1].as_ref().unwrap().is_err(), "the bad file fails");
    assert!(results[2].as_ref().unwrap().is_ok());
    let calls = h.log.infers();
    assert!(
        calls.iter().any(|c| c.len() == 3),
        "the three queued files ran as one unit: {calls:?}"
    );
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn cancel_while_queued_frees_the_slot() {
    let script = FakeScript {
        infer_delay: Duration::from_millis(200),
        ..FakeScript::default()
    };
    let mut cfg = config();
    cfg.diar_queue_size = 1;
    let h = Harness::new(script, cfg);
    let (c0, _p0, _k0) = h.job(Class::Bulk, 1, 5.0);
    let busy = {
        let handle = h.handle.clone();
        tokio::spawn(async move { handle.diarize(&c0, request("busy", 5.0)).await })
    };
    assert!(eventually(|| !h.log.events().is_empty()).await);
    // One queued file fills the queue of size 1 ...
    let (c1, _p1, k1) = h.job(Class::Bulk, 1, 5.0);
    let queued = {
        let handle = h.handle.clone();
        let c1 = c1.clone();
        tokio::spawn(async move { handle.diarize(&c1, request("queued", 5.0)).await })
    };
    tokio::time::sleep(Duration::from_millis(30)).await;
    let (c2, _p2, _k2) = h.job(Class::Bulk, 1, 5.0);
    assert!(matches!(
        h.handle.diarize(&c2, request("rejected", 5.0)).await,
        Err(DiarError::QueueFull(Class::Bulk))
    ));
    // ... and cancelling it makes room at once, without waiting for the unit in flight.
    k1.cancel();
    assert!(matches!(queued.await.unwrap(), Err(DiarError::Cancelled)));
    h.handle.diarize(&c2, request("fits", 5.0)).await.unwrap();
    busy.await.unwrap().unwrap();
    let ran: Vec<String> = h.log.infers().into_iter().flatten().collect();
    assert!(!ran.contains(&"queued".to_owned()), "never ran: {ran:?}");
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn cancel_in_flight_defers_release_and_drops_the_result() {
    let script = FakeScript {
        infer_delay: Duration::from_millis(300),
        ..FakeScript::default()
    };
    let h = Harness::new(script, config());
    let (ctx, permit, cancel) = h.job(Class::Bulk, 1, 600.0);
    let work = {
        let handle = h.handle.clone();
        let ctx = ctx.clone();
        tokio::spawn(async move { handle.diarize(&ctx, request("long", 600.0)).await })
    };
    assert!(eventually(|| !h.log.events().is_empty()).await);
    cancel.cancel();
    assert!(matches!(work.await.unwrap(), Err(DiarError::Cancelled)));
    drop(permit);
    drop(ctx);
    assert!(
        h.admission.snapshot().inflight_audio_s > 0.0,
        "the budget stays charged while the unit is on the GPU"
    );
    assert!(
        eventually(|| h.admission.snapshot().inflight_audio_s == 0.0).await,
        "and is released once the unit returns"
    );
    assert!(
        !h.log.events().iter().any(|e| e == "finish_start:long"),
        "clustering of a cancelled job is skipped: {:?}",
        h.log.events()
    );
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn embed_units_coalesce_across_requests() {
    let script = FakeScript {
        infer_delay: Duration::from_millis(150),
        ..FakeScript::default()
    };
    let h = Harness::new(script, config());
    // Keep the runner busy with a diarization so the three embed requests queue together.
    let (c0, _p0, _k0) = h.job(Class::Bulk, 1, 5.0);
    let busy = {
        let handle = h.handle.clone();
        tokio::spawn(async move { handle.diarize(&c0, request("busy", 5.0)).await })
    };
    assert!(eventually(|| !h.log.events().is_empty()).await);
    let mut asks = Vec::new();
    for axis in [1.0_f32, 2.0, 3.0] {
        let (ctx, p, k) = h.job(Class::Interactive, axis as u8, 1.0);
        let handle = h.handle.clone();
        asks.push(tokio::spawn(async move {
            let _keep = (p, k);
            handle
                .embed(&ctx, (0..10).map(|_| vec![axis; 800]).collect())
                .await
        }));
    }
    busy.await.unwrap().unwrap();
    for (axis, ask) in [1usize, 2, 3].into_iter().zip(asks) {
        let vectors = ask.await.unwrap().unwrap();
        assert_eq!(vectors.len(), 10);
        // The fake puts a one on the axis named by a window's first sample: each request got
        // its own windows back, in order.
        assert!(vectors.iter().all(|v| v.as_ref().unwrap()[axis] == 1.0));
    }
    assert_eq!(
        h.log.embeds(),
        vec![30],
        "three requests of 10 became one unit of 30"
    );
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_device_fault_trips_the_latch_and_fails_what_follows() {
    let script = FakeScript {
        device_fault: true,
        ..FakeScript::default()
    };
    let h = Harness::new(script, config());
    let (ctx, _p, _c) = h.job(Class::Bulk, 1, 5.0);
    let first = h.handle.diarize(&ctx, request("a", 5.0)).await;
    assert!(matches!(first, Err(DiarError::DeviceFault(_))));
    assert!(h.latch().is_tripped());
    assert!(matches!(h.readiness.state(), ReadyState::Faulted(_)));
    let embed = h.handle.embed(&ctx, vec![vec![1.0; 800]]).await.unwrap();
    assert!(matches!(embed[0], Err(DiarError::DeviceFault(_))));
    assert!(
        !h.log.events().iter().any(|e| e.starts_with("embed")),
        "no model call after a device fault"
    );
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn work_queued_at_shutdown_fails_with_runner_stopped() {
    let script = FakeScript {
        infer_delay: Duration::from_millis(200),
        ..FakeScript::default()
    };
    let h = Harness::new(script, config());
    let (c0, _p0, _k0) = h.job(Class::Bulk, 1, 5.0);
    let busy = {
        let handle = h.handle.clone();
        tokio::spawn(async move { handle.diarize(&c0, request("busy", 5.0)).await })
    };
    assert!(eventually(|| !h.log.events().is_empty()).await);
    let (c1, _p1, _k1) = h.job(Class::Bulk, 1, 5.0);
    let queued = {
        let handle = h.handle.clone();
        tokio::spawn(async move { handle.diarize(&c1, request("queued", 5.0)).await })
    };
    tokio::time::sleep(Duration::from_millis(30)).await;
    let (c2, _p2, _k2) = h.job(Class::Bulk, 1, 5.0);
    let handle = h.handle.clone();
    h.stop().await;
    assert!(matches!(
        queued.await.unwrap(),
        Err(DiarError::RunnerStopped)
    ));
    busy.await.unwrap().unwrap();
    // The runner is gone: new work is refused rather than queued for ever.
    assert!(matches!(
        handle.diarize(&c2, request("late", 5.0)).await,
        Err(DiarError::RunnerStopped)
    ));
}

/// Two seconds of audio per axis: the fake embeds a window onto the axis named by its first
/// sample, so each second of the recording picks an axis.
fn pcm() -> Arc<dyn HostPcm> {
    let mut v = Vec::new();
    for axis in [1.0_f32, 2.0, 3.0] {
        v.extend(std::iter::repeat_n(axis, 2 * 16_000));
    }
    Arc::new(v)
}

fn item(id: &str, windows: &[(f64, f64)]) -> EmbedItemSpec {
    EmbedItemSpec {
        id: id.to_owned(),
        windows: windows.to_vec(),
    }
}

fn stage(h: &Harness, rule: WindowRule, per_request: usize) -> EmbedStage {
    EmbedStage::new(h.handle.clone(), rule, 4, per_request)
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn items_are_pooled_with_quality_and_skips_carry_a_reason() {
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Interactive, 1, 6.0);
    let s = stage(&h, WindowRule::NativeLength, 512);
    let job = EmbedJob {
        pcm: pcm(),
        items: vec![
            item("two", &[(0.0, 1.0), (2.0, 3.0)]),
            item("one", &[(4.0, 5.0)]),
            item("none", &[]),
            item("short", &[(0.0, 0.01)]),
            item("outside", &[(60.0, 61.0)]),
        ],
        request_gender: false,
    };
    let done = s.run(&ctx, job).await.unwrap();
    let by_id = |id: &str| done.results.iter().find(|r| r.id == id).unwrap();
    let two = by_id("two").outcome.as_ref().unwrap();
    assert_eq!(two.windows_used, 2);
    assert!(two.quality.unwrap().abs() < 1e-6, "two orthogonal axes");
    let one = by_id("one").outcome.as_ref().unwrap();
    assert_eq!((one.windows_used, one.quality), (1, None));
    assert!((one.vector[3] - 1.0).abs() < 1e-6);
    assert_eq!(by_id("none").outcome, Err(Skip::NoWindows));
    assert_eq!(by_id("short").outcome, Err(Skip::TooShort));
    assert_eq!(by_id("outside").outcome, Err(Skip::OutOfRange));
    assert_eq!(
        done.results
            .iter()
            .map(|r| r.id.as_str())
            .collect::<Vec<_>>(),
        ["two", "one", "none", "short", "outside"],
        "request order"
    );
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_request_over_the_window_bound_is_invalid_and_runs_nothing() {
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Interactive, 1, 6.0);
    let s = stage(&h, WindowRule::NativeLength, 2);
    let job = EmbedJob {
        pcm: pcm(),
        items: vec![item("a", &[(0.0, 1.0), (1.0, 2.0), (2.0, 3.0)])],
        request_gender: false,
    };
    let err = s.run(&ctx, job).await.unwrap_err();
    assert!(matches!(err, EngineError::InvalidArgument(_)), "{err:?}");
    assert!(h.log.embeds().is_empty());
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_backwards_span_is_the_callers_mistake() {
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Interactive, 1, 6.0);
    let s = stage(&h, WindowRule::NativeLength, 512);
    let job = EmbedJob {
        pcm: pcm(),
        items: vec![item("a", &[(3.0, 1.0)])],
        request_gender: false,
    };
    assert!(matches!(
        s.run(&ctx, job).await.unwrap_err(),
        EngineError::InvalidArgument(_)
    ));
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn windows_run_in_units_no_larger_than_the_unit_bound() {
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Interactive, 1, 6.0);
    let s = stage(&h, WindowRule::NativeLength, 512);
    let spans: Vec<(f64, f64)> = (0..10)
        .map(|i| (f64::from(i) * 0.5, f64::from(i) * 0.5 + 0.5))
        .collect();
    let job = EmbedJob {
        pcm: pcm(),
        items: vec![item("many", &spans)],
        request_gender: false,
    };
    s.run(&ctx, job).await.unwrap();
    assert_eq!(h.log.embeds(), vec![4, 4, 2]);
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn the_diarization_stage_maps_overlap_and_carries_what_the_job_brought() {
    use ot_engine_diar::{DiarJob, DiarizationStage};
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Bulk, 1, 10.0);
    let stage = DiarizationStage::new(h.handle.clone(), Arc::clone(&h.metrics));
    let job = DiarJob {
        pcm: audio(10.0),
        file_id: "f".into(),
        opts: DiarOptions {
            return_centroids: true,
            request_gender: false,
        },
        detect_overlap: true,
        overlap_min_duration_s: 0.25,
        carry: "carried",
    };
    let done = stage.run(&ctx, job).await.unwrap();
    assert_eq!(done.carry, "carried");
    assert_eq!(done.diarization.centroids.len(), 2);
    // The fake's two turns touch end to end: no overlap.
    assert!(done.overlap.regions.is_empty());
    assert!((done.duration.0 - 10.0).abs() < 1e-9);
    h.stop().await;
}

/// Counts its calls and answers by the first sample of the clip: 2.0 or more is male.
#[derive(Default)]
struct ByFirstSample {
    calls: std::sync::atomic::AtomicUsize,
}

impl GenderClassifier for ByFirstSample {
    fn classify(&self, clip: &[f32]) -> Result<Probabilities, GenderError> {
        self.calls.fetch_add(1, std::sync::atomic::Ordering::SeqCst);
        Ok(if clip[0] >= 2.0 {
            [0.1, 0.9]
        } else {
            [0.8, 0.2]
        })
    }
}

impl ByFirstSample {
    fn calls(&self) -> usize {
        self.calls.load(std::sync::atomic::Ordering::SeqCst)
    }
}

fn speaker_gender(model: &Arc<ByFirstSample>) -> SpeakerGender {
    SpeakerGender::new(model.clone(), GenderPolicy::default())
}

/// Ten seconds: the first five carry 1.0, the last five 2.0, which is where the fake puts the
/// turns of `SPEAKER_00` and `SPEAKER_01`.
fn two_voices() -> Arc<dyn HostPcm> {
    let mut v = vec![1.0_f32; 5 * 16_000];
    v.extend(std::iter::repeat_n(2.0_f32, 5 * 16_000));
    Arc::new(v)
}

fn diar_job(request_gender: bool) -> ot_engine_diar::DiarJob {
    ot_engine_diar::DiarJob {
        pcm: two_voices(),
        file_id: "f".into(),
        opts: DiarOptions {
            return_centroids: false,
            request_gender,
        },
        detect_overlap: false,
        overlap_min_duration_s: 0.0,
        carry: (),
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn request_gender_false_never_runs_the_model() {
    use ot_engine_diar::DiarizationStage;
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Bulk, 1, 10.0);
    let model = Arc::new(ByFirstSample::default());
    let stage = DiarizationStage::new(h.handle.clone(), Arc::clone(&h.metrics))
        .with_gender(speaker_gender(&model));
    let done = stage.run(&ctx, diar_job(false)).await.unwrap();
    assert_eq!(done.diarization.gender, None);
    assert_eq!(model.calls(), 0);
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn requested_gender_is_one_verdict_per_speaker_from_its_own_turns() {
    use ot_engine_diar::DiarizationStage;
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Bulk, 1, 10.0);
    let model = Arc::new(ByFirstSample::default());
    let stage = DiarizationStage::new(h.handle.clone(), Arc::clone(&h.metrics))
        .with_gender(speaker_gender(&model));
    let done = stage.run(&ctx, diar_job(true)).await.unwrap();
    let verdicts: Vec<(String, String, u32)> = done
        .diarization
        .gender
        .expect("gender was requested and a model is loaded")
        .into_iter()
        .map(|(l, g)| (l.to_string(), g.label, g.windows))
        .collect();
    assert_eq!(
        verdicts,
        [
            ("SPEAKER_00".to_owned(), "female".to_owned(), 1),
            ("SPEAKER_01".to_owned(), "male".to_owned(), 1),
        ]
    );
    assert_eq!(model.calls(), 2);
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn requested_gender_without_a_model_is_answered_without_genders() {
    use ot_engine_diar::DiarizationStage;
    let h = Harness::new(FakeScript::default(), config());
    let (ctx, _p, _c) = h.job(Class::Bulk, 1, 10.0);
    let stage = DiarizationStage::new(h.handle.clone(), Arc::clone(&h.metrics));
    let done = stage.run(&ctx, diar_job(true)).await.unwrap();
    assert_eq!(done.diarization.gender, None);
    assert_eq!(done.diarization.exclusive.len(), 2);
    h.stop().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn embed_classifies_each_item_from_its_windows_only_when_asked() {
    let h = Harness::new(FakeScript::default(), config());
    let model = Arc::new(ByFirstSample::default());
    let s = stage(&h, WindowRule::NativeLength, 512).with_gender(speaker_gender(&model));
    let job = |request_gender| EmbedJob {
        pcm: two_voices(),
        items: vec![
            item("low", &[(0.0, 3.0)]),
            item("high", &[(6.0, 9.0)]),
            item("none", &[]),
        ],
        request_gender,
    };
    let (ctx, _p, _c) = h.job(Class::Interactive, 1, 10.0);
    let done = s.run(&ctx, job(false)).await.unwrap();
    assert!(done.results.iter().all(|r| r.gender.is_none()));
    assert_eq!(model.calls(), 0, "not asked, not run");

    let done = s.run(&ctx, job(true)).await.unwrap();
    let labels: Vec<Option<&str>> = done
        .results
        .iter()
        .map(|r| r.gender.as_ref().map(|g| g.label.as_str()))
        .collect();
    assert_eq!(labels, [Some("female"), Some("male"), None]);
    assert_eq!(model.calls(), 2);
    h.stop().await;
}

/// Dropping a runner frees the backend before the drop returns, not later on the detached
/// runner thread while the process exits (the CUDA libraries' exit handlers raced that free).
#[tokio::test]
async fn dropping_the_runner_frees_the_backend_before_it_returns() {
    let h = Harness::new(FakeScript::default(), config());
    assert_eq!(h.log.unloads.load(std::sync::atomic::Ordering::SeqCst), 0);
    let log = Arc::clone(&h.log);
    drop(h);
    assert_eq!(log.unloads.load(std::sync::atomic::Ordering::SeqCst), 1);
}

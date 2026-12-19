//! Live diarization's two calls on the runner, on the scripted backend: a tick's windows are one
//! segmentation call and its local speakers one masked-embedding call, whatever the number of
//! windows, and a stopped runner fails them instead of leaving the caller waiting.

#![expect(
    clippy::unwrap_used,
    reason = "helpers outside #[test] functions; a failed unwrap is a failed test"
)]

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::admission::NoDeviceArena;
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, FairnessKey, JobCtx, JobId, JobSpec, Permit,
    Readiness,
};
use ot_engine_diar::fake::{FAKE_FRAMES, FakeBackend, FakeLog, FakeScript, voice};
use ot_engine_diar::{DiarError, DiarOptions, DiarRequest, MaskedItem, Runner, RunnerConfig};
use tokio::time::Instant;
use tokio_util::sync::CancellationToken;

fn config() -> RunnerConfig {
    RunnerConfig {
        diar_queue_size: 4,
        embed_queue_size: 4,
        max_files_per_unit: 1,
        max_windows_per_unit: 32,
        diar_queue_delay: Duration::ZERO,
        embed_queue_delay: Duration::ZERO,
        finish_workers: 1,
        finish_capacity: 2,
        backfill_min_share: 0.0,
        live_reserve: Duration::ZERO,
        live_follow_up: ot_engine_diar::DEFAULT_LIVE_FOLLOW_UP,
    }
}

fn start() -> (Runner, Arc<FakeLog>, Admission) {
    start_with(FakeScript::default(), config())
}

fn start_with(script: FakeScript, cfg: RunnerConfig) -> (Runner, Arc<FakeLog>, Admission) {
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
            max_audio_seconds_in_flight: 1_000.0,
            unknown_duration_s: 60.0,
        },
        readiness,
        Arc::new(NoDeviceArena),
        metrics,
    );
    (runner, log, admission)
}

fn live_job(admission: &Admission) -> (JobCtx, Permit) {
    job_of(admission, Class::Live)
}

fn job_of(admission: &Admission, class: Class) -> (JobCtx, Permit) {
    let spec = JobSpec {
        id: JobId(uuid::Uuid::new_v4()),
        file_ref: uuid::Uuid::nil(),
        class,
        fairness: FairnessKey::default(),
        declared_duration: Some(AudioSeconds(20.0)),
        deadline: Duration::from_secs(10),
        device_bytes: 0,
    };
    let permit = admission.try_admit(&spec).unwrap();
    let (ctx, _rx) = JobCtx::new(
        &spec,
        &permit,
        CancellationToken::new(),
        Instant::now() + Duration::from_secs(10),
    );
    (ctx, permit)
}

/// A 10 s window: voice 1 in the first half, voice 2 in the second.
fn window() -> Arc<[f32]> {
    (0..160_000)
        .map(|i| if i < 80_000 { voice(1) } else { voice(2) })
        .collect()
}

#[tokio::test]
async fn a_tick_of_two_windows_is_one_segment_call_and_one_embed_call() {
    let (runner, log, admission) = start();
    let handle = runner.handle();
    let (ctx, _permit) = live_job(&admission);
    let windows = vec![window(), window()];

    let segs = handle.segment(&ctx, windows.clone()).await.unwrap();
    assert_eq!(segs.len(), 2);
    let seg = segs[0].as_ref().unwrap();
    assert_eq!((seg.frames, seg.speakers), (FAKE_FRAMES, 3));
    let first: Vec<f32> = seg.column(0).collect();
    assert_eq!(first[0], 1.0, "voice 1 opens the window");
    assert_eq!(first[FAKE_FRAMES - 1], 0.0, "and is silent at its end");

    let items: Vec<MaskedItem> = (0..2)
        .flat_map(|w| {
            let s = segs[w].as_ref().unwrap();
            (0..2).map(move |k| MaskedItem {
                window: w,
                mask: s.column(k).collect(),
                clean_mask: s.column(k).collect(),
            })
        })
        .collect();
    let embeds = handle.embed_masked(&ctx, windows, items).await.unwrap();
    assert_eq!(embeds.len(), 4);
    let axis = |i: usize| embeds[i].as_ref().unwrap().iter().position(|&x| x == 1.0);
    assert_eq!((axis(0), axis(1), axis(2)), (Some(1), Some(2), Some(1)));

    assert_eq!(
        log.segments(),
        vec![2],
        "one segmentation call for the tick"
    );
    assert_eq!(log.masked(), vec![4], "one embedding call for the tick");
    runner.shutdown().await;
}

#[tokio::test]
async fn a_stopped_runner_refuses_live_work() {
    let (runner, _log, admission) = start();
    let handle = runner.handle();
    runner.shutdown().await;
    let (ctx, _permit) = live_job(&admission);
    let r = handle.segment(&ctx, vec![window()]).await;
    assert!(matches!(r, Err(DiarError::RunnerStopped)), "{r:?}");
}

/// One tick as the online diarizer makes it: the segmentation of its window, then the masked
/// embedding of a speaker in it.
async fn tick(handle: &ot_engine_diar::RunnerHandle, ctx: &JobCtx) {
    let segs = handle.segment(ctx, vec![window()]).await.unwrap();
    let seg = segs[0].as_ref().unwrap();
    let items = vec![MaskedItem {
        window: 0,
        mask: seg.column(0).collect(),
        clean_mask: seg.column(0).collect(),
    }];
    handle
        .embed_masked(ctx, vec![window()], items)
        .await
        .unwrap();
}

/// The model calls in order, by kind: `infer`, `segment` and `embed_masked`.
fn calls(log: &FakeLog) -> Vec<String> {
    log.events()
        .into_iter()
        .filter_map(|e| e.split(':').next().map(str::to_owned))
        .filter(|k| matches!(k.as_str(), "infer" | "segment" | "embed_masked"))
        .collect()
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn live_ticks_run_whole_between_batch_units_and_batch_keeps_its_share() {
    // A loaded batch queue of 150 ms units and a live diarizer ticking beside it. A tick's two
    // calls must run back to back (a batch unit between them holds the tick a whole unit), and
    // after each batch unit a tick due within the reserve runs before the next unit; batch
    // still gets every unit done.
    let script = FakeScript {
        infer_delay: Duration::from_millis(150),
        ..FakeScript::default()
    };
    let cfg = RunnerConfig {
        diar_queue_size: 8,
        // Both holds are far longer than the production defaults (a tick's 25 ms wake-up, the
        // 300 ms tick period) so a loaded host that wakes the test task late cannot let a batch
        // unit in; a hold ends the moment the awaited call arrives, so the run is not slower.
        live_reserve: Duration::from_secs(1),
        live_follow_up: Duration::from_secs(2),
        ..config()
    };
    let (runner, log, admission) = start_with(script, cfg);
    let handle = runner.handle();
    let batch: Vec<_> = (0..8)
        .map(|i| {
            let (ctx, permit) = job_of(&admission, Class::Bulk);
            let h = handle.clone();
            tokio::spawn(async move {
                let _permit = permit;
                let req = DiarRequest {
                    audio: Arc::new(vec![0.0_f32; 16_000]),
                    file_id: format!("f{i}"),
                    opts: DiarOptions::default(),
                };
                h.diarize(&ctx, req).await
            })
        })
        .collect();
    let (ctx, _permit) = live_job(&admission);
    for _ in 0..6 {
        tick(&handle, &ctx).await;
        tokio::time::sleep(Duration::from_millis(200)).await;
    }
    for b in batch {
        b.await.unwrap().unwrap();
    }
    let calls = calls(&log);
    let segments = calls.iter().filter(|c| *c == "segment").count();
    assert_eq!(segments, 6, "{calls:?}");
    for (i, c) in calls.iter().enumerate() {
        if c == "segment" {
            assert_eq!(
                calls.get(i + 1).map(String::as_str),
                Some("embed_masked"),
                "a batch unit split a tick: {calls:?}"
            );
        }
    }
    let last_tick = calls.iter().rposition(|c| c == "embed_masked").unwrap();
    let first_tick = calls.iter().position(|c| c == "segment").unwrap();
    let back_to_back = calls[first_tick..last_tick]
        .windows(2)
        .filter(|w| w[0] == "infer" && w[1] == "infer")
        .count();
    assert_eq!(
        back_to_back, 0,
        "a tick due within the reserve waited a second unit: {calls:?}"
    );
    assert_eq!(
        calls.iter().filter(|c| *c == "infer").count(),
        8,
        "{calls:?}"
    );
    runner.shutdown().await;
}

#[tokio::test(flavor = "multi_thread", worker_threads = 4)]
async fn a_live_runner_of_its_own_ticks_while_a_batch_unit_runs() {
    // A batch unit cannot be interrupted, so on a shared runner a tick waits for the whole unit
    // in flight (seconds for a long recording). With a runner of its own over a second copy of
    // the models, live never queues behind batch: the tick is answered while the unit runs.
    let script = FakeScript {
        infer_delay: Duration::from_secs(3),
        ..FakeScript::default()
    };
    let (batch, batch_log, admission) = start_with(script, config());
    let live_log = FakeLog::new();
    let readiness = Readiness::new();
    let live = Runner::spawn(
        FakeBackend::new(FakeScript::default(), Arc::clone(&live_log)),
        config(),
        Arc::new(EngineMetrics::default()),
        readiness.fault_latch(),
        tokio::runtime::Handle::current(),
    )
    .unwrap();
    let runner = batch.with_live_runner(live);
    let handle = runner.handle();
    let (ctx, permit) = job_of(&admission, Class::Bulk);
    let h = handle.clone();
    let unit = tokio::spawn(async move {
        let _permit = permit;
        let req = DiarRequest {
            audio: Arc::new(vec![0.0_f32; 16_000]),
            file_id: "long".into(),
            opts: DiarOptions::default(),
        };
        h.diarize(&ctx, req).await
    });
    let deadline = Instant::now() + Duration::from_secs(2);
    while batch_log.infers().is_empty() {
        assert!(Instant::now() < deadline, "the batch unit never started");
        tokio::time::sleep(Duration::from_millis(5)).await;
    }
    let (live_ctx, _live_permit) = live_job(&admission);
    let started = Instant::now();
    tick(&handle, &live_ctx).await;
    let waited = started.elapsed();
    assert!(
        waited < Duration::from_secs(1),
        "the tick waited {waited:?} for the batch unit"
    );
    assert!(!unit.is_finished(), "the batch unit was still running");
    assert_eq!(calls(&live_log), ["segment", "embed_masked"]);
    assert_eq!(calls(&batch_log), ["infer"]);
    unit.await.unwrap().unwrap();
    runner.shutdown().await;
}

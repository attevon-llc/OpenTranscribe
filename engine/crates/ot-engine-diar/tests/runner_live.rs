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
use ot_engine_diar::{DiarError, MaskedItem, Runner, RunnerConfig};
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
    }
}

fn start() -> (Runner, Arc<FakeLog>, Admission) {
    let log = FakeLog::new();
    let metrics = Arc::new(EngineMetrics::default());
    let readiness = Readiness::new();
    readiness.set_ready();
    let runner = Runner::spawn(
        FakeBackend::new(FakeScript::default(), Arc::clone(&log)),
        config(),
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
    let spec = JobSpec {
        id: JobId(uuid::Uuid::new_v4()),
        file_ref: uuid::Uuid::nil(),
        class: Class::Live,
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

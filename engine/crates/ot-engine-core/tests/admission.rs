//! Admission: budget, readiness, device bytes, retry hint, correction, deferred release.

use std::sync::Arc;
use std::time::Duration;

use ot_engine_core::admission::{DeviceCapacity, MAX_RETRY, MIN_RETRY, NoDeviceArena};
use ot_engine_core::metrics::EngineMetrics;
use ot_engine_core::{
    Admission, AdmissionLimits, AudioSeconds, Class, EngineError, FairnessKey, JobId, JobSpec,
    Readiness, RejectReason,
};

fn spec(seconds: Option<f64>) -> JobSpec {
    JobSpec {
        id: JobId(uuid::Uuid::new_v4()),
        file_ref: uuid::Uuid::new_v4(),
        class: Class::Bulk,
        fairness: FairnessKey::default(),
        declared_duration: seconds.map(AudioSeconds),
        deadline: Duration::from_secs(3600),
        device_bytes: 0,
    }
}

fn admission_with(
    max: f64,
    device: Arc<dyn DeviceCapacity>,
) -> (Admission, Readiness, Arc<EngineMetrics>) {
    let readiness = Readiness::new();
    readiness.set_ready();
    let metrics = Arc::new(EngineMetrics::default());
    let adm = Admission::new(
        AdmissionLimits {
            max_audio_seconds_in_flight: max,
            unknown_duration_s: 3600.0,
        },
        readiness.clone(),
        device,
        Arc::clone(&metrics),
    );
    (adm, readiness, metrics)
}

fn admission(max: f64) -> (Admission, Readiness, Arc<EngineMetrics>) {
    admission_with(max, Arc::new(NoDeviceArena))
}

fn approx(a: f64, b: f64) -> bool {
    (a - b).abs() < 1e-6
}

#[test]
fn admits_within_budget_and_refuses_over_it() {
    let (adm, _r, metrics) = admission(100.0);
    let _a = adm.try_admit(&spec(Some(60.0))).unwrap();
    let rej = adm.try_admit(&spec(Some(50.0))).unwrap_err();
    assert_eq!(rej.reason, RejectReason::AudioBudget);
    assert_eq!(rej.retry_after, Duration::from_secs(1), "no history: 1 s");
    let _b = adm.try_admit(&spec(Some(40.0))).unwrap();
    assert!(approx(adm.snapshot().inflight_audio_s, 100.0));
    let text = metrics.render().unwrap();
    assert!(text.contains("ot_engine_admission_rejections_total{reason=\"audio_budget\"} 1"));
    assert!(text.contains("ot_engine_inflight_audio_seconds 100"));
}

#[test]
fn an_unknown_duration_is_charged_the_configured_default() {
    let (adm, _r, _m) = admission(10_000.0);
    let p = adm.try_admit(&spec(None)).unwrap();
    assert!(approx(p.defer_release().charged().0, 3600.0));
}

#[test]
fn a_job_larger_than_the_budget_runs_alone() {
    let (adm, _r, _m) = admission(100.0);
    let big = adm.try_admit(&spec(Some(500.0))).unwrap();
    assert_eq!(
        adm.try_admit(&spec(Some(1.0))).unwrap_err().reason,
        RejectReason::AudioBudget
    );
    drop(big);
    assert!(approx(adm.snapshot().inflight_audio_s, 0.0));
}

#[test]
fn not_ready_and_draining_are_unavailable() {
    let readiness = Readiness::new();
    let adm = Admission::new(
        AdmissionLimits {
            max_audio_seconds_in_flight: 100.0,
            unknown_duration_s: 1.0,
        },
        readiness.clone(),
        Arc::new(NoDeviceArena),
        Arc::new(EngineMetrics::default()),
    );
    let rej = adm.try_admit(&spec(Some(1.0))).unwrap_err();
    assert_eq!(rej.reason, RejectReason::NotReady);
    assert!(matches!(
        EngineError::from(rej),
        EngineError::Unavailable(_)
    ));
    readiness.set_ready();
    assert!(adm.try_admit(&spec(Some(1.0))).is_ok());
    readiness.start_draining();
    let rej = adm.try_admit(&spec(Some(1.0))).unwrap_err();
    assert_eq!(rej.reason, RejectReason::Draining);
    assert!(matches!(
        EngineError::from(rej),
        EngineError::Unavailable(_)
    ));
    readiness.fault_latch().trip("cuda");
    assert_eq!(
        adm.try_admit(&spec(Some(1.0))).unwrap_err().reason,
        RejectReason::NotReady
    );
}

struct Free(u64);
impl DeviceCapacity for Free {
    fn available_bytes(&self) -> Option<u64> {
        Some(self.0)
    }
}

#[test]
fn device_bytes_are_checked_against_the_governor() {
    let (adm, _r, _m) = admission_with(100.0, Arc::new(Free(1000)));
    let mut s = spec(Some(1.0));
    s.device_bytes = 2000;
    let rej = adm.try_admit(&s).unwrap_err();
    assert_eq!(rej.reason, RejectReason::DeviceBytes);
    assert!(matches!(
        EngineError::from(rej),
        EngineError::ResourceExhausted {
            reason: RejectReason::DeviceBytes,
            ..
        }
    ));
    s.device_bytes = 500;
    assert!(adm.try_admit(&s).is_ok());
}

#[test]
fn duration_correction_updates_the_budget() {
    let (adm, _r, _m) = admission(100.0);
    let p = adm.try_admit(&spec(None)).unwrap();
    // Charged the unknown default (3600 s) because nothing else was in flight.
    assert_eq!(
        adm.try_admit(&spec(Some(1.0))).unwrap_err().reason,
        RejectReason::AudioBudget
    );
    p.defer_release().correct(AudioSeconds(30.0));
    assert!(approx(adm.snapshot().inflight_audio_s, 30.0));
    let _q = adm.try_admit(&spec(Some(70.0))).unwrap();
    drop(p);
    assert!(approx(adm.snapshot().inflight_audio_s, 70.0));
}

#[test]
fn a_hold_defers_the_release_until_it_is_dropped() {
    let (adm, _r, metrics) = admission(100.0);
    let permit = adm.try_admit(&spec(Some(40.0))).unwrap();
    let unit = permit.defer_release();
    drop(permit);
    let snap = adm.snapshot();
    assert!(
        approx(snap.inflight_audio_s, 40.0),
        "still charged while the unit runs"
    );
    assert!(approx(snap.deferred_audio_s, 40.0));
    assert!(
        metrics
            .render()
            .unwrap()
            .contains("ot_engine_deferred_release_audio_seconds 40")
    );
    drop(unit);
    let snap = adm.snapshot();
    assert!(approx(snap.inflight_audio_s, 0.0));
    assert!(approx(snap.deferred_audio_s, 0.0));
}

#[test]
fn a_permit_without_holds_is_not_reported_as_deferred() {
    let (adm, _r, _m) = admission(100.0);
    let permit = adm.try_admit(&spec(Some(40.0))).unwrap();
    drop(permit);
    assert!(approx(adm.snapshot().deferred_audio_s, 0.0));
}

#[tokio::test(start_paused = true)]
async fn retry_hint_tracks_throughput() {
    let (adm, _r, _m) = admission(100.0);
    // 100 audio-seconds completed in 10 wall seconds: 10 audio-s per s.
    let p = adm.try_admit(&spec(Some(100.0))).unwrap();
    tokio::time::advance(Duration::from_secs(10)).await;
    p.mark_completed();
    drop(p);
    let rate1 = adm.snapshot().completion_rate.unwrap();
    assert!(approx(rate1, 10.0), "rate {rate1}");
    let _hold = adm.try_admit(&spec(Some(100.0))).unwrap();
    let slow = adm.try_admit(&spec(Some(50.0))).unwrap_err().retry_after;
    assert_eq!(slow, Duration::from_secs(5), "50 s over at 10/s");
    drop(_hold);

    // Faster completions raise the EWMA and shrink the hint.
    for _ in 0..5 {
        let p = adm.try_admit(&spec(Some(100.0))).unwrap();
        tokio::time::advance(Duration::from_secs(1)).await;
        p.mark_completed();
    }
    let rate2 = adm.snapshot().completion_rate.unwrap();
    assert!(rate2 > rate1 * 5.0, "rate {rate2}");
    let _hold = adm.try_admit(&spec(Some(100.0))).unwrap();
    let fast = adm.try_admit(&spec(Some(50.0))).unwrap_err().retry_after;
    assert!(fast < slow, "{fast:?} < {slow:?}");
    assert!(fast >= MIN_RETRY);

    // Clamps.
    assert_eq!(
        adm.rejection(RejectReason::AudioBudget, 0.001).retry_after,
        MIN_RETRY
    );
    assert_eq!(
        adm.rejection(RejectReason::AudioBudget, 1e9).retry_after,
        MAX_RETRY
    );
}

#[tokio::test(start_paused = true)]
async fn a_cancelled_job_does_not_count_as_throughput() {
    let (adm, _r, _m) = admission(100.0);
    let p = adm.try_admit(&spec(Some(100.0))).unwrap();
    tokio::time::advance(Duration::from_secs(1)).await;
    drop(p);
    assert_eq!(adm.snapshot().completion_rate, None);
}

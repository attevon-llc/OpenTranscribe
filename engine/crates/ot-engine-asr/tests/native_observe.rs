//! What the native Whisper backend reports while it serves a job, on the synthetic Whisper on
//! the FP32 host reference lane: the decode lane's group-steps by kind and the device thread's
//! time around its checks by phase (`ot_whisper::observe`), through the [`Budget`]'s observer the
//! engine binds to its metrics.

#![cfg(feature = "native")]

use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Mutex, PoisonError};
use std::time::{Duration, Instant};

use ot_engine_asr::testing::job_ctx_for;
use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_engine_asr::{AsrBackend, PcmSource, Submission, window_channel};
use ot_engine_core::{Class, FairnessKey};
use ot_whisper::observe::{
    CheckPhase, Direction, Memory, ModelObserver, ModelOp, StepKind, TransferKind,
};
use tokio_util::sync::CancellationToken;

mod native_support;

use native_support::{Res, audio, batcher, collect, descriptor, model, options, run, windows};

/// Group-steps by kind and phase reports by phase.
#[derive(Debug, Default)]
struct Recorder {
    steps: Mutex<[u64; 3]>,
    phases: Mutex<[(usize, f64); CheckPhase::ALL.len()]>,
}

impl ModelObserver for Recorder {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64, _: Memory) {}

    fn group_steps(&self, kind: StepKind, steps: u64) {
        self.steps.lock().unwrap_or_else(PoisonError::into_inner)[kind as usize] += steps;
    }

    fn check_phase(&self, phase: CheckPhase, seconds: f64) {
        let mut phases = self.phases.lock().unwrap_or_else(PoisonError::into_inner);
        phases[phase as usize].0 += 1;
        phases[phase as usize].1 += seconds;
    }
}

fn backend(dir: &Path, observer: Arc<dyn ModelObserver>) -> Res<NativeWhisper> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
            decode_capture: false,
        },
        batcher: batcher(256),
        budget: Budget {
            observer,
            ..Budget::default()
        },
        residence: NativeResidence::Fixed,
    };
    Ok(NativeWhisper::start(
        descriptor()?,
        &config,
        Arc::new(|_| {}),
    )?)
}

#[test]
fn a_job_reports_its_lane_steps_and_every_check_phase() -> Res {
    let dir = model()?;
    let recorder = Arc::new(Recorder::default());
    let whisper = backend(dir.path(), Arc::clone(&recorder) as Arc<dyn ModelObserver>)?;
    let (pcm, chunks) = audio()?;
    let results = run(&whisper, &pcm, windows(&chunks, 1))?;
    whisper.shutdown(Duration::from_secs(30))?;
    assert!(!results.is_empty());
    let steps = *recorder
        .steps
        .lock()
        .unwrap_or_else(PoisonError::into_inner);
    // The alignment runs as one pass of rows, so the retired replay kind stays at zero.
    for kind in StepKind::ALL {
        let count = steps[kind as usize];
        if kind == StepKind::Replay {
            assert_eq!(
                count, 0,
                "replay steps after the one-pass alignment: {steps:?}"
            );
        } else {
            assert!(count > 0, "no {kind:?} steps: {steps:?}");
        }
    }
    let phases = *recorder
        .phases
        .lock()
        .unwrap_or_else(PoisonError::into_inner);
    for phase in CheckPhase::ALL {
        let (count, seconds) = phases[phase as usize];
        assert!(count > 0 && seconds > 0.0, "no {phase:?}: {phases:?}");
    }
    Ok(())
}

/// Windows aligned so far: one `ModelOp::Align` per aligned window.
#[derive(Debug, Default)]
struct Aligned(AtomicUsize);

impl ModelObserver for Aligned {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64, _: Memory) {}

    fn exec(&self, op: ModelOp, items: usize, _seconds: f64) {
        if op == ModelOp::Align {
            self.0.fetch_add(items, Ordering::SeqCst);
        }
    }
}

/// Waits up to `limit` for `aligned` to reach `n`; returns what it reached.
fn aligned_within(aligned: &Aligned, n: usize, limit: Duration) -> usize {
    let start = Instant::now();
    loop {
        let got = aligned.0.load(Ordering::SeqCst);
        if got >= n || start.elapsed() > limit {
            return got;
        }
        std::thread::sleep(Duration::from_millis(20));
    }
}

#[test]
fn a_job_that_reads_its_results_slowly_does_not_stop_the_lane() -> Res {
    let dir = model()?;
    let aligned = Arc::new(Aligned::default());
    let whisper = backend(dir.path(), Arc::clone(&aligned) as Arc<dyn ModelObserver>)?;
    let (pcm, chunks) = audio()?;
    let (one, two) = (windows(&chunks, 1), windows(&chunks, 2));
    // A sink of one result that nobody reads: its second result has nowhere to go.
    let (ctx, _permit) = job_ctx_for(
        1,
        Class::Bulk,
        FairnessKey::default(),
        CancellationToken::new(),
    )?;
    let (sink, stalled) = window_channel(1);
    let first = one.len();
    whisper.submit(
        &ctx,
        PcmSource::Host(&*pcm),
        &options(),
        Submission { windows: one, sink },
    )?;
    assert_eq!(
        aligned_within(&aligned, first, Duration::from_secs(60)),
        first
    );
    // A second job behind it: decoding it must not wait for the first job's reader.
    let (ctx2, _permit2) = job_ctx_for(
        2,
        Class::Bulk,
        FairnessKey::default(),
        CancellationToken::new(),
    )?;
    let (sink2, stream2) = window_channel(two.len());
    let second = two.len();
    whisper.submit(
        &ctx2,
        PcmSource::Host(&*pcm),
        &options(),
        Submission {
            windows: two,
            sink: sink2,
        },
    )?;
    let reached = aligned_within(&aligned, first + second, Duration::from_secs(60));
    // The first job's reader arrives: every result, in window order.
    let got = collect(stalled);
    let indices: Vec<u32> = got
        .iter()
        .map(|o| o.as_ref().map_or(u32::MAX, |w| w.index))
        .collect();
    assert_eq!(
        reached,
        first + second,
        "the lane stopped behind a slow reader"
    );
    assert_eq!(indices, (0..first as u32).collect::<Vec<_>>());
    assert_eq!(collect(stream2).len(), second);
    whisper.shutdown(Duration::from_secs(30))?;
    Ok(())
}

//! What the native Whisper backend reports while it serves a job, on the synthetic Whisper on
//! the FP32 host reference lane: the decode lane's group-steps by kind and the device thread's
//! time around its checks by phase (`ot_whisper::observe`), through the [`Budget`]'s observer the
//! engine binds to its metrics.

#![cfg(feature = "native")]

use std::path::Path;
use std::sync::{Arc, Mutex, PoisonError};
use std::time::Duration;

use ot_engine_asr::whisper::native::{
    Budget, LaneSizes, NativeConfig, NativeDevice, NativeResidence, NativeWhisper,
};
use ot_whisper::observe::{CheckPhase, Direction, ModelObserver, StepKind, TransferKind};

mod native_support;

use native_support::{Res, audio, batcher, descriptor, model, run, windows};

/// Group-steps by kind and phase reports by phase.
#[derive(Debug, Default)]
struct Recorder {
    steps: Mutex<[u64; 3]>,
    phases: Mutex<[(usize, f64); 5]>,
}

impl ModelObserver for Recorder {
    fn transfer(&self, _: Direction, _: TransferKind, _: u64) {}

    fn group_steps(&self, kind: StepKind, steps: u64) {
        self.steps.lock().unwrap_or_else(PoisonError::into_inner)[kind as usize] += steps;
    }

    fn check_phase(&self, phase: CheckPhase, seconds: f64) {
        let mut phases = self.phases.lock().unwrap_or_else(PoisonError::into_inner);
        phases[phase as usize].0 += 1;
        phases[phase as usize].1 += seconds;
    }
}

fn backend(dir: &Path, observer: Arc<Recorder>) -> Res<NativeWhisper> {
    let config = NativeConfig {
        dir: dir.to_path_buf(),
        device: NativeDevice::Host,
        sizes: LaneSizes {
            groups: 3,
            width: 2,
            steps_per_check: 8,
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
    let whisper = backend(dir.path(), Arc::clone(&recorder))?;
    let (pcm, chunks) = audio()?;
    let results = run(&whisper, &pcm, windows(&chunks, 1))?;
    whisper.shutdown(Duration::from_secs(30))?;
    assert!(!results.is_empty());
    let steps = *recorder
        .steps
        .lock()
        .unwrap_or_else(PoisonError::into_inner);
    for kind in StepKind::ALL {
        assert!(steps[kind as usize] > 0, "no {kind:?} steps: {steps:?}");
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

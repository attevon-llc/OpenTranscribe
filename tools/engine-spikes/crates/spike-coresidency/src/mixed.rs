//! The mixed-load soak: every engine loops on its own thread for a fixed time while VRAM is
//! sampled one minute at a time, so growth (an unbounded allocator cache) shows as a rising
//! floor from minute to minute.

use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use scriptrs::LongFormTranscriptionPipeline;
use serde::Serialize;
use spike_common::gpu::GpuTarget;
use spike_common::stats::Summary;
use spike_common::vram::{DEFAULT_INTERVAL, VramSampler, VramStats};
use spike_common::{Result, SpikeError};
use spike_diar::engine::Diarizer;

use crate::engines::{run_parakeet, run_speakrs};

/// What one engine did during the soak.
#[derive(Debug, Serialize)]
pub struct EngineLoad {
    /// Engine name.
    pub engine: &'static str,
    /// Completed runs.
    pub iterations: usize,
    /// Per-run wall seconds.
    pub seconds: Option<Summary>,
    /// Error that ended the loop, if any.
    pub error: Option<String>,
}

/// The soak's result.
#[derive(Debug, Serialize)]
pub struct MixedLoad {
    /// Requested duration.
    pub duration_s: u64,
    /// One entry per minute (the last may be shorter).
    pub vram_per_minute: Vec<VramStats>,
    /// Per-engine counts and timings.
    pub engines: Vec<EngineLoad>,
}

/// The engines to loop. A `None` engine is left out.
pub struct Engines<'a> {
    /// speakrs pipeline.
    pub speakrs: &'a mut Diarizer,
    /// scriptrs pipeline. `&mut` because the pipeline is not `Sync`: it can move to a worker
    /// thread but not be shared between threads.
    pub parakeet: &'a mut LongFormTranscriptionPipeline,
    /// CTranslate2 Whisper, when the leg is built and requested.
    #[cfg(feature = "ct2")]
    pub ct2: Option<&'a crate::engines::ct2::Whisper>,
}

fn worker(
    engine: &'static str,
    stop: &AtomicBool,
    mut job: impl FnMut() -> Result<f64>,
) -> EngineLoad {
    let mut seconds = Vec::new();
    let mut error = None;
    while !stop.load(Ordering::Acquire) {
        match job() {
            Ok(wall) => seconds.push(wall),
            Err(e) => {
                error = Some(e.to_string());
                break;
            }
        }
    }
    EngineLoad {
        engine,
        iterations: seconds.len(),
        seconds: Summary::of(&seconds),
        error,
    }
}

/// Run every engine in a loop for `duration_s` seconds on `audio`.
///
/// # Errors
///
/// Returns the VRAM sampler's error; engine errors are recorded in the result instead, so one
/// engine failing does not hide what the others did.
pub fn run(
    target: GpuTarget,
    duration_s: u64,
    engines: Engines<'_>,
    audio: &[f32],
) -> Result<MixedLoad> {
    let stop = AtomicBool::new(false);
    let stop = &stop;
    let Engines {
        speakrs,
        parakeet,
        #[cfg(feature = "ct2")]
        ct2,
    } = engines;
    std::thread::scope(|scope| {
        #[cfg_attr(
            not(feature = "ct2"),
            expect(unused_mut, reason = "only the CTranslate2 leg adds a third worker")
        )]
        let mut handles = vec![
            scope.spawn(move || worker("speakrs", stop, || run_speakrs(speakrs, audio))),
            scope.spawn(move || worker("scriptrs", stop, || run_parakeet(parakeet, audio))),
        ];
        #[cfg(feature = "ct2")]
        if let Some(model) = ct2 {
            handles.push(scope.spawn(move || {
                worker("ctranslate2", stop, || {
                    crate::engines::ct2::run(model, audio)
                })
            }));
        }
        let sampled = sample_minutes(target, duration_s);
        stop.store(true, Ordering::Release);
        let mut loads = Vec::new();
        for handle in handles {
            loads.push(
                handle
                    .join()
                    .map_err(|_| SpikeError::Invalid("engine worker panicked".into()))?,
            );
        }
        Ok(MixedLoad {
            duration_s,
            vram_per_minute: sampled?,
            engines: loads,
        })
    })
}

fn sample_minutes(target: GpuTarget, duration_s: u64) -> Result<Vec<VramStats>> {
    let deadline = Instant::now() + Duration::from_secs(duration_s);
    let mut minutes = Vec::new();
    loop {
        let left = deadline.saturating_duration_since(Instant::now());
        if left.is_zero() {
            return Ok(minutes);
        }
        let sampler = VramSampler::start_nvml(target, DEFAULT_INTERVAL)?;
        // The soak window itself: this thread has nothing else to do while the workers run.
        std::thread::sleep(left.min(Duration::from_secs(60)));
        minutes.push(sampler.finish()?);
    }
}

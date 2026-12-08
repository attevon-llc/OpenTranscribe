//! VRAM sampling during a run.
//!
//! A background thread reads the target card's used memory every 100 ms (default) through NVML
//! and keeps the baseline (first sample, taken before the work starts), the floor (lowest sample)
//! and the peak. NVML reports whole-card use, so a spike run needs the card to itself, which M0
//! guarantees by stopping every stack first.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, mpsc};
use std::thread::JoinHandle;
use std::time::Duration;

use crate::error::{Result, SpikeError};
use crate::gpu::GpuTarget;

/// Default sampling interval, per the measurement brief.
pub const DEFAULT_INTERVAL: Duration = Duration::from_millis(100);

/// A source of used-memory readings.
pub trait MemoryProbe {
    /// Bytes of device memory in use right now.
    ///
    /// # Errors
    ///
    /// Returns an error when the reading cannot be taken.
    fn used_bytes(&mut self) -> Result<u64>;
}

/// Summary of one sampled run. All sizes are bytes of whole-card use.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct VramStats {
    /// First sample, taken when sampling started.
    pub baseline_bytes: u64,
    /// Lowest sample seen.
    pub floor_bytes: u64,
    /// Highest sample seen.
    pub peak_bytes: u64,
    /// Number of samples taken.
    pub samples: u64,
    /// Sampling interval in milliseconds.
    pub interval_ms: u64,
    /// Samples that failed to read; a non-zero value means the peak may be understated.
    pub read_errors: u64,
}

impl VramStats {
    /// Peak use above the baseline: what the run itself added.
    #[must_use]
    pub fn peak_over_baseline_bytes(&self) -> u64 {
        self.peak_bytes.saturating_sub(self.baseline_bytes)
    }
}

/// A running sampler. Call [`VramSampler::finish`] to stop it and collect the statistics.
#[derive(Debug)]
pub struct VramSampler {
    stop: Arc<AtomicBool>,
    handle: JoinHandle<VramStats>,
}

impl VramSampler {
    /// Start sampling the card named by `target` through NVML.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Nvml`] when NVML cannot initialise or the card cannot be opened.
    pub fn start_nvml(target: GpuTarget, interval: Duration) -> Result<Self> {
        Self::start_with(move || NvmlProbe::open(target.physical_index), interval)
    }

    /// Start sampling with a probe built inside the sampler thread.
    ///
    /// The factory runs on the new thread because NVML device handles borrow their `Nvml`
    /// instance and cannot be moved between threads together with it.
    ///
    /// # Errors
    ///
    /// Returns the factory's error, or the first sample's error, when sampling cannot start.
    pub fn start_with<P, F>(factory: F, interval: Duration) -> Result<Self>
    where
        P: MemoryProbe,
        F: FnOnce() -> Result<P> + Send + 'static,
    {
        let stop = Arc::new(AtomicBool::new(false));
        let thread_stop = Arc::clone(&stop);
        let (ready_tx, ready_rx) = mpsc::sync_channel::<Result<()>>(1);
        let handle =
            std::thread::spawn(move || run_sampler(factory, interval, &thread_stop, &ready_tx));
        match ready_rx.recv() {
            Ok(Ok(())) => Ok(Self { stop, handle }),
            Ok(Err(error)) => {
                let _stats = handle.join();
                Err(error)
            }
            Err(_) => Err(SpikeError::Nvml(
                "sampler thread ended before its first sample".into(),
            )),
        }
    }

    /// Stop sampling and return the statistics.
    ///
    /// # Errors
    ///
    /// Returns [`SpikeError::Nvml`] when the sampler thread panicked.
    pub fn finish(self) -> Result<VramStats> {
        self.stop.store(true, Ordering::Release);
        self.handle
            .join()
            .map_err(|_| SpikeError::Nvml("sampler thread panicked".into()))
    }
}

fn run_sampler<P, F>(
    factory: F,
    interval: Duration,
    stop: &AtomicBool,
    ready: &mpsc::SyncSender<Result<()>>,
) -> VramStats
where
    P: MemoryProbe,
    F: FnOnce() -> Result<P>,
{
    let interval_ms = u64::try_from(interval.as_millis()).unwrap_or(u64::MAX);
    let empty = VramStats {
        baseline_bytes: 0,
        floor_bytes: 0,
        peak_bytes: 0,
        samples: 0,
        interval_ms,
        read_errors: 0,
    };
    let mut probe = match factory() {
        Ok(probe) => probe,
        Err(error) => {
            let _sent = ready.send(Err(error));
            return empty;
        }
    };
    let first = match probe.used_bytes() {
        Ok(bytes) => bytes,
        Err(error) => {
            let _sent = ready.send(Err(error));
            return empty;
        }
    };
    let _sent = ready.send(Ok(()));
    let mut stats = VramStats {
        baseline_bytes: first,
        floor_bytes: first,
        peak_bytes: first,
        samples: 1,
        ..empty
    };
    while !stop.load(Ordering::Acquire) {
        std::thread::sleep(interval);
        record(&mut stats, probe.used_bytes());
    }
    record(&mut stats, probe.used_bytes());
    stats
}

fn record(stats: &mut VramStats, reading: Result<u64>) {
    match reading {
        Ok(bytes) => {
            stats.floor_bytes = stats.floor_bytes.min(bytes);
            stats.peak_bytes = stats.peak_bytes.max(bytes);
            stats.samples += 1;
        }
        Err(_) => stats.read_errors += 1,
    }
}

/// NVML-backed probe for one physical card.
struct NvmlProbe {
    nvml: nvml_wrapper::Nvml,
    index: u32,
}

impl NvmlProbe {
    fn open(index: u32) -> Result<Self> {
        let nvml = nvml_wrapper::Nvml::init().map_err(|e| SpikeError::Nvml(e.to_string()))?;
        nvml.device_by_index(index)
            .map_err(|e| SpikeError::Nvml(format!("device {index}: {e}")))?;
        Ok(Self { nvml, index })
    }
}

impl MemoryProbe for NvmlProbe {
    fn used_bytes(&mut self) -> Result<u64> {
        let device = self
            .nvml
            .device_by_index(self.index)
            .map_err(|e| SpikeError::Nvml(format!("device {}: {e}", self.index)))?;
        let info = device
            .memory_info()
            .map_err(|e| SpikeError::Nvml(format!("memory_info: {e}")))?;
        Ok(info.used)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::VecDeque;

    struct Scripted(VecDeque<Result<u64>>, u64);

    impl MemoryProbe for Scripted {
        fn used_bytes(&mut self) -> Result<u64> {
            self.0.pop_front().unwrap_or(Ok(self.1))
        }
    }

    #[test]
    fn tracks_baseline_floor_and_peak() {
        let script = VecDeque::from([Ok(100), Ok(400), Ok(250), Ok(90)]);
        let sampler =
            VramSampler::start_with(move || Ok(Scripted(script, 90)), Duration::from_millis(1))
                .unwrap();
        std::thread::sleep(Duration::from_millis(60));
        let stats = sampler.finish().unwrap();
        assert_eq!(stats.baseline_bytes, 100);
        assert_eq!(stats.peak_bytes, 400);
        assert_eq!(stats.floor_bytes, 90);
        assert_eq!(stats.peak_over_baseline_bytes(), 300);
        assert!(stats.samples >= 4);
    }

    #[test]
    fn counts_failed_reads_instead_of_hiding_them() {
        let script = VecDeque::from([Ok(10), Err(SpikeError::Nvml("gone".into()))]);
        let sampler =
            VramSampler::start_with(move || Ok(Scripted(script, 10)), Duration::from_millis(1))
                .unwrap();
        std::thread::sleep(Duration::from_millis(30));
        assert_eq!(sampler.finish().unwrap().read_errors, 1);
    }

    #[test]
    fn a_probe_that_cannot_open_is_an_error_not_an_empty_run() {
        let result = VramSampler::start_with(
            || Err::<Scripted, _>(SpikeError::Nvml("no driver".into())),
            Duration::from_millis(1),
        );
        assert!(matches!(result, Err(SpikeError::Nvml(_))));
    }
}

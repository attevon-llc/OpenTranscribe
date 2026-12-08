//! NVML VRAM sampling during a run (every 100 ms by default), recording floor and peak.

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::JoinHandle;
use std::time::Duration;

use nvml_wrapper::Nvml;
use nvml_wrapper::enums::device::UsedGpuMemory;
use serde::Serialize;

/// Default sampling period required by the measurement plan.
pub const DEFAULT_INTERVAL: Duration = Duration::from_millis(100);

/// VRAM floor and peak over a run, device-wide and for this process alone.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize)]
pub struct VramSummary {
    /// Physical GPU index sampled.
    pub physical_index: u32,
    /// Device name from NVML.
    pub device_name: String,
    /// Sampling period in milliseconds.
    pub interval_ms: u64,
    /// Number of samples taken.
    pub samples: u64,
    /// Lowest device-wide used bytes seen.
    pub device_floor_bytes: u64,
    /// Highest device-wide used bytes seen.
    pub device_peak_bytes: u64,
    /// Highest bytes NVML attributes to this process (0 when NVML cannot attribute).
    pub process_peak_bytes: u64,
    /// Device total bytes.
    pub device_total_bytes: u64,
}

impl VramSummary {
    /// Folds one observation into the summary.
    pub fn observe(&mut self, device_used: u64, process_used: Option<u64>) {
        self.device_floor_bytes = if self.samples == 0 {
            device_used
        } else {
            self.device_floor_bytes.min(device_used)
        };
        self.device_peak_bytes = self.device_peak_bytes.max(device_used);
        if let Some(own) = process_used {
            self.process_peak_bytes = self.process_peak_bytes.max(own);
        }
        self.samples += 1;
    }
}

/// A background NVML sampler. Stop it with [`VramSampler::stop`] to get the summary.
pub struct VramSampler {
    stop: Arc<AtomicBool>,
    summary: Arc<Mutex<VramSummary>>,
    handle: Option<JoinHandle<()>>,
}

/// Failure to start sampling.
#[derive(Debug, thiserror::Error)]
#[error("NVML sampler for GPU {index}: {reason}")]
pub struct SamplerError {
    index: u32,
    reason: String,
}

impl VramSampler {
    /// Starts sampling physical GPU `physical_index` every `interval`.
    ///
    /// # Errors
    /// NVML initialisation or device lookup failed.
    pub fn start(physical_index: u32, interval: Duration) -> Result<Self, SamplerError> {
        let fail = |reason: String| SamplerError {
            index: physical_index,
            reason,
        };
        let nvml = Nvml::init().map_err(|e| fail(e.to_string()))?;
        let (name, total) = {
            let device = nvml
                .device_by_index(physical_index)
                .map_err(|e| fail(e.to_string()))?;
            let total = device.memory_info().map_err(|e| fail(e.to_string()))?.total;
            (device.name().map_err(|e| fail(e.to_string()))?, total)
        };
        let summary = Arc::new(Mutex::new(VramSummary {
            physical_index,
            device_name: name,
            interval_ms: u64::try_from(interval.as_millis()).unwrap_or(u64::MAX),
            device_total_bytes: total,
            ..VramSummary::default()
        }));
        let stop = Arc::new(AtomicBool::new(false));
        let handle = {
            let (stop, summary) = (Arc::clone(&stop), Arc::clone(&summary));
            std::thread::spawn(move || {
                sample_loop(&nvml, physical_index, interval, &stop, &summary)
            })
        };
        Ok(Self {
            stop,
            summary,
            handle: Some(handle),
        })
    }

    /// Stops the sampler and returns the summary.
    #[must_use]
    pub fn stop(mut self) -> VramSummary {
        self.stop.store(true, Ordering::Release);
        if let Some(handle) = self.handle.take() {
            // A panicked sampler leaves whatever it had folded in; the summary is still valid.
            let _ = handle.join();
        }
        self.summary
            .lock()
            .map(|guard| guard.clone())
            .unwrap_or_else(|poisoned| poisoned.into_inner().clone())
    }
}

impl Drop for VramSampler {
    fn drop(&mut self) {
        self.stop.store(true, Ordering::Release);
    }
}

fn sample_loop(
    nvml: &Nvml,
    index: u32,
    interval: Duration,
    stop: &AtomicBool,
    summary: &Mutex<VramSummary>,
) {
    let Ok(device) = nvml.device_by_index(index) else {
        return;
    };
    let pid = std::process::id();
    while !stop.load(Ordering::Acquire) {
        if let Ok(info) = device.memory_info() {
            let own = device.running_compute_processes().ok().and_then(|procs| {
                procs
                    .into_iter()
                    .find(|p| p.pid == pid)
                    .and_then(|p| match p.used_gpu_memory {
                        UsedGpuMemory::Used(bytes) => Some(bytes),
                        UsedGpuMemory::Unavailable => None,
                    })
            });
            if let Ok(mut guard) = summary.lock() {
                guard.observe(info.used, own);
            }
        }
        std::thread::sleep(interval);
    }
}

/// Free VRAM in bytes on `physical_index` right now (used for load-order and cache-growth
/// readings that need a point value, not a series).
///
/// # Errors
/// NVML failure.
pub fn free_bytes(physical_index: u32) -> Result<u64, SamplerError> {
    let fail = |reason: String| SamplerError {
        index: physical_index,
        reason,
    };
    let nvml = Nvml::init().map_err(|e| fail(e.to_string()))?;
    let device = nvml
        .device_by_index(physical_index)
        .map_err(|e| fail(e.to_string()))?;
    Ok(device.memory_info().map_err(|e| fail(e.to_string()))?.free)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn observe_tracks_floor_and_peak() {
        let mut summary = VramSummary::default();
        summary.observe(500, Some(100));
        summary.observe(300, None);
        summary.observe(900, Some(400));
        assert_eq!(summary.device_floor_bytes, 300);
        assert_eq!(summary.device_peak_bytes, 900);
        assert_eq!(summary.process_peak_bytes, 400);
        assert_eq!(summary.samples, 3);
    }
}

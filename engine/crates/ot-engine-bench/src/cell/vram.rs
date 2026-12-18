//! The VRAM peak of a run: a sampler thread over a `VramProbe`.
//!
//! The real probe is NVML (`nvml-wrapper`, loaded at run time, so the crate builds without a
//! driver): `Device::memory_info().used` of one card, the same number `nvidia-smi` shows and the
//! one the engine's 8% headroom rule is stated against. Docs:
//! <https://docs.rs/nvml-wrapper/0.13.0/nvml_wrapper/struct.Device.html#method.memory_info>.
//!
//! NVML numbers cards by PCI bus order. CUDA numbers them fastest first unless
//! `CUDA_DEVICE_ORDER=PCI_BUS_ID`, so the runner takes the NVML index explicitly and the engine
//! must be started with that order for both to mean the same card.

use std::path::PathBuf;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread::JoinHandle;
use std::time::Duration;

use nvml_wrapper::Nvml;

/// Cards this project never touches (`OT_FORBIDDEN_GPUS`, comma separated; default `0`).
pub(crate) const FORBIDDEN_ENV: &str = "OT_FORBIDDEN_GPUS";

/// Reads how much device memory is in use.
pub(crate) trait VramProbe: Send {
    /// Bytes in use now.
    ///
    /// # Errors
    ///
    /// A message when the reading fails.
    fn used_bytes(&mut self) -> Result<u64, String>;
}

/// NVML's `memory.used` of one card.
pub(crate) struct NvmlProbe {
    nvml: Nvml,
    index: u32,
}

impl std::fmt::Debug for NvmlProbe {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("NvmlProbe")
            .field("index", &self.index)
            .finish_non_exhaustive()
    }
}

impl NvmlProbe {
    /// Opens NVML and checks the card exists.
    ///
    /// # Errors
    ///
    /// A message when the driver library cannot be loaded or the card is not there.
    pub(crate) fn open(index: u32) -> Result<Self, String> {
        let nvml = Nvml::init().map_err(|e| format!("NVML: {e}"))?;
        nvml.device_by_index(index)
            .map_err(|e| format!("NVML device {index}: {e}"))?;
        Ok(Self { nvml, index })
    }
}

impl VramProbe for NvmlProbe {
    fn used_bytes(&mut self) -> Result<u64, String> {
        self.nvml
            .device_by_index(self.index)
            .and_then(|d| d.memory_info())
            .map(|m| m.used)
            .map_err(|e| format!("NVML device {}: {e}", self.index))
    }
}

/// A decimal number of bytes in a file, for a host where something else watches the card.
#[derive(Debug)]
pub(crate) struct FileProbe {
    path: PathBuf,
}

impl FileProbe {
    /// A probe reading `path` at each sample.
    #[must_use]
    pub(crate) const fn new(path: PathBuf) -> Self {
        Self { path }
    }
}

impl VramProbe for FileProbe {
    fn used_bytes(&mut self) -> Result<u64, String> {
        let text = std::fs::read_to_string(&self.path)
            .map_err(|e| format!("{}: {e}", self.path.display()))?;
        text.trim()
            .parse()
            .map_err(|e| format!("{}: `{}`: {e}", self.path.display(), text.trim()))
    }
}

/// Refuses a card listed in `forbidden` (the value of [`FORBIDDEN_ENV`]; `None` means `0`).
///
/// # Errors
///
/// A message naming the card.
pub(crate) fn refuse_forbidden(index: u32, forbidden: Option<&str>) -> Result<(), String> {
    let list = forbidden.unwrap_or("0");
    if list
        .split(',')
        .filter_map(|s| s.trim().parse::<u32>().ok())
        .any(|f| f == index)
    {
        return Err(format!(
            "GPU {index} is in {FORBIDDEN_ENV} and is never touched"
        ));
    }
    Ok(())
}

/// What the sampler saw.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct Peak {
    /// Highest reading, bytes.
    pub bytes: u64,
    /// Readings taken.
    pub samples: u64,
}

/// A running sampler.
#[derive(Debug)]
pub(crate) struct VramSampler {
    stop: Arc<AtomicBool>,
    thread: JoinHandle<Result<Peak, String>>,
}

impl VramSampler {
    /// Takes a first reading now and then one every `interval` until [`VramSampler::stop`].
    ///
    /// # Errors
    ///
    /// The first reading's error: a probe that cannot read at all is a broken harness.
    pub(crate) fn start(mut probe: Box<dyn VramProbe>, interval: Duration) -> Result<Self, String> {
        let first = probe.used_bytes()?;
        let stop = Arc::new(AtomicBool::new(false));
        let flag = Arc::clone(&stop);
        let thread = std::thread::spawn(move || {
            let mut peak = Peak {
                bytes: first,
                samples: 1,
            };
            while !flag.load(Ordering::Acquire) {
                std::thread::sleep(interval);
                let used = probe.used_bytes()?;
                peak.bytes = peak.bytes.max(used);
                peak.samples += 1;
            }
            // One last reading, so a run shorter than the interval still sees its end.
            let used = probe.used_bytes()?;
            peak.bytes = peak.bytes.max(used);
            peak.samples += 1;
            Ok(peak)
        });
        Ok(Self { stop, thread })
    }

    /// Stops sampling and returns the peak.
    ///
    /// # Errors
    ///
    /// A message when a reading failed or the thread died.
    pub(crate) fn stop(self) -> Result<Peak, String> {
        self.stop.store(true, Ordering::Release);
        self.thread
            .join()
            .map_err(|_| "the VRAM sampler thread panicked".to_owned())?
    }
}

#[cfg(test)]
mod tests {
    use std::sync::atomic::AtomicUsize;

    use super::*;

    /// Returns `values` in order, then the last one for ever; counts its calls.
    struct Script {
        values: Vec<u64>,
        calls: Arc<AtomicUsize>,
    }

    impl VramProbe for Script {
        fn used_bytes(&mut self) -> Result<u64, String> {
            let n = self.calls.fetch_add(1, Ordering::SeqCst);
            Ok(self.values[n.min(self.values.len() - 1)])
        }
    }

    #[test]
    fn the_peak_is_the_highest_reading_not_the_last() {
        let calls = Arc::new(AtomicUsize::new(0));
        let probe = Script {
            values: vec![100, 900, 300, 200],
            calls: Arc::clone(&calls),
        };
        let sampler = VramSampler::start(Box::new(probe), Duration::from_millis(1)).unwrap();
        let deadline = std::time::Instant::now() + Duration::from_secs(10);
        while calls.load(Ordering::SeqCst) < 6 && std::time::Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(1));
        }
        let peak = sampler.stop().unwrap();
        assert_eq!(peak.bytes, 900);
        assert!(peak.samples >= 6, "{peak:?}");
    }

    #[test]
    fn a_probe_that_cannot_read_stops_the_run_before_it_starts() {
        let dir = tempfile::tempdir().unwrap();
        let probe = FileProbe::new(dir.path().join("missing"));
        assert!(VramSampler::start(Box::new(probe), Duration::from_millis(1)).is_err());
    }

    #[test]
    fn the_file_probe_reads_a_decimal_byte_count() {
        let dir = tempfile::tempdir().unwrap();
        let file = dir.path().join("used");
        std::fs::write(&file, "123456\n").unwrap();
        assert_eq!(FileProbe::new(file).used_bytes().unwrap(), 123_456);
    }

    #[test]
    fn card_zero_is_refused_by_default_and_the_list_can_change() {
        assert!(refuse_forbidden(0, None).is_err());
        assert!(refuse_forbidden(1, None).is_ok());
        assert!(refuse_forbidden(1, Some("0, 1")).is_err());
        assert!(refuse_forbidden(0, Some("2")).is_ok());
    }
}

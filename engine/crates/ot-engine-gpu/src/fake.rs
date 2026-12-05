//! Test doubles for the traits that reach a real card. Compiled for tests and under the
//! `test-support` feature only; nothing in a production path constructs them.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, PoisonError};

use crate::nvml::{NvmlDeviceInfo, NvmlReading, NvmlSource};
use crate::{GpuError, VramProbe};

/// A [`VramProbe`] whose free memory the test sets.
#[derive(Debug)]
pub struct FakeProbe {
    free: AtomicU64,
    total: u64,
}

impl FakeProbe {
    /// A device of `total` bytes with `free` bytes free.
    pub fn new(free: u64, total: u64) -> Self {
        Self {
            free: AtomicU64::new(free),
            total,
        }
    }

    /// Change what the device reports free, as another process would.
    pub fn set_free(&self, free: u64) {
        self.free.store(free, Ordering::SeqCst);
    }
}

impl VramProbe for FakeProbe {
    fn mem_info(&self) -> Result<(u64, u64), GpuError> {
        Ok((self.free.load(Ordering::SeqCst), self.total))
    }
}

/// An [`NvmlSource`] over a fixed list of cards, logging every UUID it is asked about.
#[derive(Debug, Default)]
pub struct FakeNvml {
    devices: Vec<NvmlDeviceInfo>,
    reading: Mutex<Option<NvmlReading>>,
    asked: Mutex<Vec<String>>,
}

impl FakeNvml {
    /// NVML seeing exactly `devices`.
    pub fn new(devices: Vec<NvmlDeviceInfo>) -> Self {
        Self {
            devices,
            ..Self::default()
        }
    }

    /// What [`NvmlSource::reading`] returns from now on.
    pub fn set_reading(&self, reading: NvmlReading) {
        *self.reading.lock().unwrap_or_else(PoisonError::into_inner) = Some(reading);
    }

    /// Every UUID a query named, in order.
    pub fn asked(&self) -> Vec<String> {
        self.asked
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }

    fn ask(&self, uuid: &str) {
        self.asked
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(uuid.to_owned());
    }
}

impl NvmlSource for FakeNvml {
    fn device_count(&self) -> Result<u32, GpuError> {
        Ok(u32::try_from(self.devices.len()).unwrap_or(u32::MAX))
    }

    fn driver_version(&self) -> Result<String, GpuError> {
        Ok("580.00".to_owned())
    }

    fn device(&self, uuid: &str) -> Result<Option<NvmlDeviceInfo>, GpuError> {
        self.ask(uuid);
        Ok(self.devices.iter().find(|d| d.uuid == uuid).cloned())
    }

    fn reading(&self, uuid: &str, _pid: u32) -> Result<NvmlReading, GpuError> {
        self.ask(uuid);
        self.reading
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .ok_or_else(|| GpuError::Nvml {
                call: "fake reading",
                message: "no reading set".to_owned(),
            })
    }
}

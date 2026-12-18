//! Test doubles for the traits that reach a real card. Compiled for tests and under the
//! `test-support` feature only; nothing in a production path constructs them.

use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

use crate::card::{CudaCard, CudaIdentity, NvmlCard, PciAddress};
use crate::clock::Clock;
use crate::device::{CopySpan, CopyToken, DeviceBackend, Direction, check_fits};
use crate::nvml::{NvmlDeviceInfo, NvmlReading, NvmlSource};
use crate::{
    EvictReason, FailureReason, GpuError, MemoryProbe, ModelEvents, ModelId, PoolStats, VramProbe,
};

/// A [`VramProbe`] whose free memory and memory pool the test sets. Its
/// [`VramProbe::release_unused`] trims the pool's reservation down to what is used, as
/// `cuMemPoolTrimTo(pool, 0)` does, and counts the calls.
#[derive(Debug)]
pub struct FakeProbe {
    free: AtomicU64,
    total: u64,
    pool: Mutex<Option<PoolStats>>,
    releases: AtomicU64,
}

impl FakeProbe {
    /// A device of `total` bytes with `free` bytes free, without a memory pool.
    pub fn new(free: u64, total: u64) -> Self {
        Self {
            free: AtomicU64::new(free),
            total,
            pool: Mutex::new(None),
            releases: AtomicU64::new(0),
        }
    }

    /// Set what the device's default memory pool reports.
    pub fn set_pool(&self, pool: PoolStats) {
        *self.pool.lock().unwrap_or_else(PoisonError::into_inner) = Some(pool);
    }

    /// How many times [`VramProbe::release_unused`] was called.
    pub fn releases(&self) -> u64 {
        self.releases.load(Ordering::SeqCst)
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

    fn pool(&self) -> Option<PoolStats> {
        *self.pool.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn release_unused(&self) -> Result<u64, GpuError> {
        self.releases.fetch_add(1, Ordering::SeqCst);
        let mut pool = self.pool.lock().unwrap_or_else(PoisonError::into_inner);
        Ok(pool.as_mut().map_or(0, |p| {
            let freed = p.reserved_bytes.saturating_sub(p.used_bytes);
            p.reserved_bytes = p.used_bytes;
            freed
        }))
    }
}

/// A [`CudaIdentity`] whose ordinals are the cards given, in that order: the CUDA numbering
/// the test sets up, `FASTEST_FIRST` or PCI order.
#[derive(Debug, Default)]
pub struct FakeCuda {
    cards: Vec<CudaCard>,
}

impl FakeCuda {
    /// Ordinal `i` is `cards[i]`.
    pub fn new(cards: Vec<CudaCard>) -> Self {
        Self { cards }
    }
}

impl CudaIdentity for FakeCuda {
    fn card(&self, ordinal: u32) -> Result<CudaCard, GpuError> {
        usize::try_from(ordinal)
            .ok()
            .and_then(|i| self.cards.get(i))
            .cloned()
            .ok_or(GpuError::NoDevice {
                ordinal,
                visible: u32::try_from(self.cards.len()).unwrap_or(u32::MAX),
            })
    }
}

/// An [`NvmlSource`] over a fixed list of cards, logging every UUID and PCI address it is
/// asked about.
#[derive(Debug, Default)]
pub struct FakeNvml {
    devices: Vec<NvmlDeviceInfo>,
    cards: Vec<NvmlCard>,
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

    /// NVML listing `cards` by PCI address, for [`NvmlSource::card_by_pci`].
    pub fn with_cards(cards: Vec<NvmlCard>) -> Self {
        Self {
            cards,
            ..Self::default()
        }
    }

    /// What [`NvmlSource::reading`] returns from now on.
    pub fn set_reading(&self, reading: NvmlReading) {
        *self.reading.lock().unwrap_or_else(PoisonError::into_inner) = Some(reading);
    }

    /// Every UUID or PCI address a query named, in order.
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

    fn card_by_pci(&self, pci: PciAddress) -> Result<Option<NvmlCard>, GpuError> {
        self.ask(&pci.to_string());
        Ok(self.cards.iter().find(|c| c.pci == pci).cloned())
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

/// One copy the fake device performed.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FakeCopy {
    /// Which way it went.
    pub direction: Direction,
    /// Bytes copied.
    pub bytes: usize,
    /// Where in the device buffer it started.
    pub device_offset: usize,
}

/// A device buffer of the fake device: plain host bytes.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct FakeBuffer(Vec<u8>);

impl FakeBuffer {
    /// The buffer's contents.
    pub fn bytes(&self) -> &[u8] {
        &self.0
    }
}

/// A pinned block of the fake device; like the real one, an upload block refuses reads.
#[derive(Debug)]
pub struct FakePinned {
    bytes: Vec<u8>,
    dir: Direction,
}

/// Completion of a fake copy; copies complete at once.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct FakeEvent(pub u64);

#[derive(Debug, Default)]
struct FakeDeviceState {
    copies: Vec<FakeCopy>,
    pinned_allocations: usize,
}

/// A [`DeviceBackend`] in host memory that logs every copy.
#[derive(Debug)]
pub struct FakeDevice {
    free: u64,
    total: u64,
    state: Mutex<FakeDeviceState>,
}

impl Default for FakeDevice {
    fn default() -> Self {
        Self::new(8 << 30, 12 << 30)
    }
}

impl FakeDevice {
    /// A device reporting `free` of `total` bytes.
    pub(crate) fn new(free: u64, total: u64) -> Self {
        Self {
            free,
            total,
            state: Mutex::default(),
        }
    }

    /// Every copy so far, in order.
    pub fn copies(&self) -> Vec<FakeCopy> {
        self.state().copies.clone()
    }

    /// How many pinned blocks were ever allocated.
    pub fn pinned_allocations(&self) -> usize {
        self.state().pinned_allocations
    }

    fn state(&self) -> MutexGuard<'_, FakeDeviceState> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn log(&self, direction: Direction, bytes: usize, device_offset: usize) -> FakeEvent {
        let mut state = self.state();
        state.copies.push(FakeCopy {
            direction,
            bytes,
            device_offset,
        });
        FakeEvent(state.copies.len() as u64)
    }
}

impl DeviceBackend for FakeDevice {
    type Buffer = FakeBuffer;
    type Event = FakeEvent;
    type Pinned = FakePinned;

    fn alloc(&self, bytes: usize) -> Result<FakeBuffer, GpuError> {
        Ok(FakeBuffer(vec![0; bytes]))
    }

    fn buffer_len(&self, buffer: &FakeBuffer) -> usize {
        buffer.0.len()
    }

    fn alloc_pinned(
        &self,
        _token: CopyToken,
        bytes: usize,
        dir: Direction,
    ) -> Result<FakePinned, GpuError> {
        self.state().pinned_allocations += 1;
        Ok(FakePinned {
            bytes: vec![0; bytes],
            dir,
        })
    }

    fn write_pinned(
        &self,
        _token: CopyToken,
        dst: &mut FakePinned,
        src: &[u8],
    ) -> Result<(), GpuError> {
        check_fits(src.len(), 0, dst.bytes.len())?;
        dst.bytes[..src.len()].copy_from_slice(src);
        Ok(())
    }

    fn read_pinned<'a>(
        &self,
        _token: CopyToken,
        src: &'a FakePinned,
    ) -> Result<&'a [u8], GpuError> {
        match src.dir {
            Direction::Upload => Err(GpuError::WriteCombinedRead),
            Direction::Download => Ok(&src.bytes),
        }
    }

    fn upload(
        &self,
        _token: CopyToken,
        src: &FakePinned,
        span: CopySpan,
        dst: &mut FakeBuffer,
    ) -> Result<FakeEvent, GpuError> {
        let CopySpan {
            len,
            device_offset: offset,
        } = span;
        check_fits(len, 0, src.bytes.len())?;
        check_fits(len, offset, dst.0.len())?;
        dst.0[offset..offset + len].copy_from_slice(&src.bytes[..len]);
        Ok(self.log(Direction::Upload, len, offset))
    }

    fn download(
        &self,
        _token: CopyToken,
        src: &FakeBuffer,
        span: CopySpan,
        dst: &mut FakePinned,
    ) -> Result<FakeEvent, GpuError> {
        let CopySpan {
            len,
            device_offset: start,
        } = span;
        check_fits(len, start, src.0.len())?;
        check_fits(len, 0, dst.bytes.len())?;
        dst.bytes[..len].copy_from_slice(&src.0[start..start + len]);
        Ok(self.log(Direction::Download, len, start))
    }

    fn synchronize(&self, _event: &FakeEvent) -> Result<(), GpuError> {
        Ok(())
    }

    fn mem_info(&self) -> Result<(u64, u64), GpuError> {
        Ok((self.free, self.total))
    }
}

/// A [`MemoryProbe`] whose measured bytes the test sets.
#[derive(Debug, Default)]
pub struct FakeMemoryProbe(AtomicU64);

impl FakeMemoryProbe {
    /// Measures `bytes` until changed.
    pub fn new(bytes: u64) -> Self {
        Self(AtomicU64::new(bytes))
    }

    /// What the allocator holds from now on.
    pub fn set(&self, bytes: u64) {
        self.0.store(bytes, Ordering::SeqCst);
    }
}

impl MemoryProbe for FakeMemoryProbe {
    fn bytes(&self) -> Result<u64, GpuError> {
        Ok(self.0.load(Ordering::SeqCst))
    }
}

/// One [`ModelEvents`] call, as recorded by [`RecordingEvents`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ModelEvent {
    /// `vram_overrun(model)`.
    Overrun(String),
    /// `model_loaded(model, loaded)`.
    Loaded(String, bool),
    /// `load_failed(model, reason)`.
    LoadFailed(String, FailureReason),
    /// `load_took(model, took)`.
    LoadTook(String, Duration),
    /// `evicted(model, reason)`.
    Evicted(String, EvictReason),
    /// `waited(model, waited)`.
    Waited(String, Duration),
}

/// [`ModelEvents`] that keeps every call, in order.
#[derive(Debug, Default)]
pub struct RecordingEvents(Mutex<Vec<ModelEvent>>);

impl RecordingEvents {
    /// Every event so far.
    pub fn events(&self) -> Vec<ModelEvent> {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .clone()
    }

    fn push(&self, e: ModelEvent) {
        self.0
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .push(e);
    }
}

impl ModelEvents for RecordingEvents {
    fn vram_overrun(&self, model: &ModelId) {
        self.push(ModelEvent::Overrun(model.as_str().to_owned()));
    }

    fn model_loaded(&self, model: &ModelId, loaded: bool) {
        self.push(ModelEvent::Loaded(model.as_str().to_owned(), loaded));
    }

    fn load_failed(&self, model: &ModelId, reason: FailureReason) {
        self.push(ModelEvent::LoadFailed(model.as_str().to_owned(), reason));
    }

    fn load_took(&self, model: &ModelId, took: Duration) {
        self.push(ModelEvent::LoadTook(model.as_str().to_owned(), took));
    }

    fn evicted(&self, model: &ModelId, reason: EvictReason) {
        self.push(ModelEvent::Evicted(model.as_str().to_owned(), reason));
    }

    fn waited(&self, model: &ModelId, waited: Duration) {
        self.push(ModelEvent::Waited(model.as_str().to_owned(), waited));
    }
}

/// A [`Clock`] that moves only when the test advances it.
#[derive(Debug)]
pub struct ManualClock {
    start: Instant,
    elapsed: Mutex<Duration>,
}

impl Default for ManualClock {
    fn default() -> Self {
        Self {
            start: Instant::now(),
            elapsed: Mutex::default(),
        }
    }
}

impl ManualClock {
    /// Move the clock forward by `by`.
    pub fn advance(&self, by: Duration) {
        *self.elapsed.lock().unwrap_or_else(PoisonError::into_inner) += by;
    }

    /// Time since the clock was made.
    pub(crate) fn elapsed(&self) -> Duration {
        *self.elapsed.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Clock for ManualClock {
    fn now(&self) -> Instant {
        self.start + self.elapsed()
    }
}

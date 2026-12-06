//! The DevicePcm arena (D16; L1-G2 part b, wave-1 plan section 10.4): a job's audio crosses
//! PCIe once, as s16, into 30 s pages on the device, and every device front end reads it there.
//!
//! - [`PcmArena`] caps the pages in use across jobs (`gpu.pcm_arena_mb`). A full arena makes
//!   [`DevicePcm::append`] wait, which stops the decode stage feeding it: the backpressure chain
//!   of [MP §3.11.2].
//! - [`DevicePcm::append`] stages each block through the [`PinnedPool`] (write-combined upload
//!   blocks, metered as pinned copies) into the page that holds it. Every sample is uploaded
//!   exactly once: a block that crosses a page boundary is split there.
//! - Uploads queue in order on the device's one copy stream, so the event of the last one
//!   ([`DevicePcm::uploaded`], `E_audio`) marks every sample appended so far as on the device. A
//!   consumer on another stream orders itself after it with a stream wait, never a host sync.
//! - Each consumer reports with [`DevicePcm::advance`] the first sample it still needs; a page
//!   wholly below every consumer's watermark goes back to the arena.

use std::collections::BTreeMap;
use std::fmt;
use std::ops::Range;
use std::sync::Arc;

use tokio::sync::{OwnedSemaphorePermit, Semaphore};

use crate::GpuError;
use crate::device::DeviceBackend;
use crate::staging::{PinnedPool, TransferSink, Upload};

/// Samples per page: 30 s at 16 kHz.
pub const PAGE_SAMPLES: usize = 480_000;
/// Bytes per page of s16 samples.
pub const PAGE_BYTES: usize = PAGE_SAMPLES * 2;

/// The device-wide cap on PCM pages (`gpu.pcm_arena_mb`). Cheap to share behind an `Arc`.
#[derive(Debug)]
pub struct PcmArena {
    permits: Arc<Semaphore>,
    pages: usize,
}

impl PcmArena {
    /// An arena of `cap_bytes`, rounded down to whole pages, at least one.
    #[must_use]
    pub fn new(cap_bytes: u64) -> Arc<Self> {
        let pages = usize::try_from(cap_bytes / PAGE_BYTES as u64)
            .unwrap_or(usize::MAX)
            .clamp(1, Semaphore::MAX_PERMITS);
        Arc::new(Self {
            permits: Arc::new(Semaphore::new(pages)),
            pages,
        })
    }

    /// Pages the arena holds at most.
    #[must_use]
    pub fn capacity_pages(&self) -> usize {
        self.pages
    }

    /// Pages in use now, across every job.
    #[must_use]
    pub fn pages_in_use(&self) -> usize {
        self.pages - self.permits.available_permits()
    }

    /// One page of the arena if one is free now, without waiting: for a consumer that holds
    /// pages on a thread it cannot block (a model runner) and has another way to go on when the
    /// arena is full. Dropping the permit gives the page back.
    #[must_use]
    pub fn try_page(&self) -> Option<PagePermit> {
        Arc::clone(&self.permits)
            .try_acquire_owned()
            .ok()
            .map(|permit| PagePermit { _permit: permit })
    }
}

/// One page of a [`PcmArena`], held until dropped.
#[derive(Debug)]
pub struct PagePermit {
    _permit: OwnedSemaphorePermit,
}

/// A reader of a job's PCM: the VAD, the ASR front end, the diarization front end.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct ConsumerId(pub u32);

struct Page<D: DeviceBackend> {
    buffer: D::Buffer,
    _permit: OwnedSemaphorePermit,
}

/// One job's audio on the device (module docs).
pub struct DevicePcm<D: DeviceBackend> {
    dev: Arc<D>,
    arena: Arc<PcmArena>,
    sink: Arc<dyn TransferSink>,
    /// By page number; `None` once freed (or before the first sample lands in it).
    pages: Vec<Option<Page<D>>>,
    samples: u64,
    uploaded: Option<D::Event>,
    watermarks: BTreeMap<ConsumerId, u64>,
    freed_below: usize,
}

impl<D: DeviceBackend> fmt::Debug for DevicePcm<D> {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("DevicePcm")
            .field("samples", &self.samples)
            .field("pages", &self.pages.len())
            .field("freed_below", &self.freed_below)
            .field("watermarks", &self.watermarks)
            .finish_non_exhaustive()
    }
}

/// The pages of a sample range, as the front-end kernels read them: sample `s` is element
/// `s % PAGE_SAMPLES` of page `s / PAGE_SAMPLES`.
#[derive(Debug)]
pub struct PcmView<'a, D: DeviceBackend> {
    /// The range asked for.
    pub range: Range<u64>,
    /// Page number of `pages[0]`.
    pub first_page: usize,
    /// The pages covering the range, in order; each a [`PAGE_BYTES`] device buffer.
    pub pages: Vec<&'a D::Buffer>,
}

impl<D: DeviceBackend> DevicePcm<D> {
    /// Samples per page, as the type's constant.
    pub const PAGE_SAMPLES: usize = PAGE_SAMPLES;

    /// An empty PCM in `arena` read by `consumers`, its copies reported to `sink`.
    pub fn new(
        dev: Arc<D>,
        arena: Arc<PcmArena>,
        consumers: &[ConsumerId],
        sink: Arc<dyn TransferSink>,
    ) -> Self {
        Self {
            dev,
            arena,
            sink,
            pages: Vec::new(),
            samples: 0,
            uploaded: None,
            watermarks: consumers.iter().map(|c| (*c, 0)).collect(),
            freed_below: 0,
        }
    }

    /// Samples appended so far.
    pub fn samples(&self) -> u64 {
        self.samples
    }

    /// Stage `block` in pinned memory and queue its upload, page by page. Waits while the arena
    /// is full or every pinned block is in flight.
    ///
    /// # Errors
    ///
    /// A failed allocation, staging write or copy; the samples before the failure stay appended.
    pub async fn append(
        &mut self,
        pool: &PinnedPool<D, Upload>,
        block: &[i16],
    ) -> Result<(), GpuError> {
        let per_copy = (pool.block_bytes() / 2).max(1);
        let mut rest = block;
        while !rest.is_empty() {
            let page = usize::try_from(self.samples / PAGE_SAMPLES as u64).unwrap_or(usize::MAX);
            let offset = usize::try_from(self.samples % PAGE_SAMPLES as u64).unwrap_or(0);
            self.ensure_page(page).await?;
            let n = rest.len().min(PAGE_SAMPLES - offset).min(per_copy);
            let (chunk, tail) = rest.split_at(n);
            let bytes: Vec<u8> = chunk.iter().flat_map(|s| s.to_le_bytes()).collect();
            let mut staged = pool.acquire().await?;
            staged.fill_from(&bytes)?;
            let buffer = self
                .pages
                .get_mut(page)
                .and_then(Option::as_mut)
                .map(|p| &mut p.buffer)
                .ok_or(GpuError::PoolClosed)?;
            let event = staged.upload(buffer, offset * 2, &*self.sink)?;
            self.uploaded = Some(event);
            self.samples += n as u64;
            rest = tail;
        }
        Ok(())
    }

    async fn ensure_page(&mut self, page: usize) -> Result<(), GpuError> {
        if self.pages.get(page).is_some_and(Option::is_some) {
            return Ok(());
        }
        let permit = Arc::clone(&self.arena.permits)
            .acquire_owned()
            .await
            .map_err(|_| GpuError::PoolClosed)?;
        let buffer = self.dev.alloc(PAGE_BYTES)?;
        if self.pages.len() <= page {
            self.pages.resize_with(page + 1, || None);
        }
        self.pages[page] = Some(Page {
            buffer,
            _permit: permit,
        });
        Ok(())
    }

    /// The event that marks every sample appended so far as on the device (`E_audio`), and how
    /// many samples that is; `None` before the first append.
    pub fn uploaded(&self) -> Option<(&D::Event, u64)> {
        self.uploaded.as_ref().map(|e| (e, self.samples))
    }

    /// The pages covering `range`, or `None` when part of it is not appended yet or a page was
    /// already freed.
    pub fn view(&self, range: Range<u64>) -> Option<PcmView<'_, D>> {
        if range.start > range.end || range.end > self.samples {
            return None;
        }
        let page_of = |s: u64| usize::try_from(s / PAGE_SAMPLES as u64).ok();
        let first_page = page_of(range.start)?;
        let last_page = if range.is_empty() {
            first_page
        } else {
            page_of(range.end - 1)?
        };
        let pages = (first_page..=last_page)
            .map(|p| {
                self.pages
                    .get(p)
                    .and_then(Option::as_ref)
                    .map(|p| &p.buffer)
            })
            .collect::<Option<Vec<_>>>()?;
        Some(PcmView {
            range,
            first_page,
            pages,
        })
    }

    /// The device buffer of page `page`, while it is held.
    pub fn page(&self, page: usize) -> Option<&D::Buffer> {
        self.pages
            .get(page)
            .and_then(Option::as_ref)
            .map(|p| &p.buffer)
    }

    /// `consumer` needs nothing below `sample` any more. Pages wholly below every consumer's
    /// watermark go back to the arena. A watermark never moves back.
    pub fn advance(&mut self, consumer: ConsumerId, sample: u64) {
        let mark = self.watermarks.entry(consumer).or_insert(0);
        *mark = (*mark).max(sample.min(self.samples));
        let low = self.watermarks.values().copied().min().unwrap_or(0);
        let below = usize::try_from(low / PAGE_SAMPLES as u64).unwrap_or(usize::MAX);
        for p in self.freed_below..below.min(self.pages.len()) {
            self.pages[p] = None;
        }
        self.freed_below = self.freed_below.max(below.min(self.pages.len()));
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn try_page_takes_a_free_page_and_gives_it_back_on_drop() {
        let arena = PcmArena::new(2 * PAGE_BYTES as u64);
        let first = arena.try_page();
        let second = arena.try_page();
        assert!(first.is_some() && second.is_some());
        assert!(
            arena.try_page().is_none(),
            "a full arena has no page to give"
        );
        assert_eq!(arena.pages_in_use(), 2);
        drop(first);
        assert_eq!(arena.pages_in_use(), 1);
        assert!(arena.try_page().is_some());
    }

    #[test]
    fn an_arena_rounds_down_to_whole_pages_and_holds_at_least_one() {
        assert_eq!(PcmArena::new(512 * 1024 * 1024).capacity_pages(), 559);
        assert_eq!(PcmArena::new(1).capacity_pages(), 1);
    }
}

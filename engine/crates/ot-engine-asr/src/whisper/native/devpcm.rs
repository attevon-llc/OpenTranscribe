//! A job's PCM on the device for native Whisper's front end: each
//! 30 s page of the job's spool crosses PCIe once, as s16, and every window cut from it is
//! featurised on the device ([`ot_whisper::input::WindowSource::Pcm`]), so no feature is uploaded.
//!
//! - Pages are uploaded on the model's own stream, the stream the lane runs on, so the lane
//!   needs no event to order itself after them (the same arrangement as `ot-whisper-bench
//!   transcribe --device-pcm`).
//! - Each page takes a permit of the engine's [`PcmArena`] (`gpu.pcm_arena_mb`). A window whose
//!   pages cannot all be held (the arena is full, or the spool has not reached the page's end)
//!   is featurised on the host instead, as before; nothing waits on the runner thread.
//! - A job's pages stay until the job's last window has left the lane (its `JobPages` is
//!   dropped with the job), so a page two windows share is uploaded once.

use std::ops::Range;
use std::sync::{Arc, Mutex, PoisonError};

use cudakit::cudarc::driver::{CudaSlice, CudaView};
use ot_engine_gpu::pcm::{PAGE_SAMPLES, PagePermit, PcmArena};
use ot_whisper::cuda::DeviceError;
use ot_whisper::input::{DevicePages, PcmSource};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::observe::{Direction, Memory, ModelObserver, TransferKind};

use crate::PcmRead;

/// The pages a window of `ranges` reads: the first to the last page any sample falls in.
#[must_use]
pub(crate) fn pages_of(ranges: &[Range<u64>]) -> Range<usize> {
    let page = |s: u64| usize::try_from(s / PAGE_SAMPLES as u64).unwrap_or(usize::MAX);
    let mut first = usize::MAX;
    let mut end = 0;
    for r in ranges.iter().filter(|r| r.end > r.start) {
        first = first.min(page(r.start));
        end = end.max(page(r.end - 1).saturating_add(1));
    }
    if first == usize::MAX {
        0..0
    } else {
        first..end
    }
}

/// One uploaded page and the arena permit it holds.
struct Page {
    buffer: CudaSlice<u8>,
    _permit: PagePermit,
}

/// One job's pages on the device (module docs).
pub(crate) struct JobPages {
    pages: Mutex<Vec<Option<Page>>>,
}

impl std::fmt::Debug for JobPages {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        let held = self
            .pages
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .iter()
            .filter(|p| p.is_some())
            .count();
        f.debug_struct("JobPages").field("held", &held).finish()
    }
}

/// Why a window's pages could not be put on the device; the window falls back to host features.
#[derive(Debug)]
pub(crate) enum Unplaced {
    /// The arena has no page free, or the spool does not hold the page's samples yet.
    NoRoom,
    /// A read or a copy failed.
    Failed(String),
}

impl JobPages {
    /// No page uploaded yet.
    #[must_use]
    pub(crate) fn new() -> Arc<Self> {
        Arc::new(Self {
            pages: Mutex::new(Vec::new()),
        })
    }

    /// Uploads every page of `pages` not on the device yet, reading it from `source` and
    /// metering each copy as PCM through `observer`; returns the bytes uploaded. A page is read
    /// whole: up to its end, or to the end of a complete spool.
    ///
    /// # Errors
    ///
    /// [`Unplaced::NoRoom`] when the arena is full or the spool has not reached a page's end;
    /// [`Unplaced::Failed`] for a failed read or copy. Pages uploaded before the error stay.
    pub(crate) fn ensure(
        &self,
        pages: Range<usize>,
        (runtime, observer): (&WhisperRuntime, &dyn ModelObserver),
        arena: &Arc<PcmArena>,
        source: &dyn PcmRead,
    ) -> Result<u64, Unplaced> {
        let mut uploaded = 0;
        let mut held = self.pages.lock().unwrap_or_else(PoisonError::into_inner);
        if held.len() < pages.end {
            held.resize_with(pages.end, || None);
        }
        for page in pages {
            if held[page].is_some() {
                continue;
            }
            let start = page as u64 * PAGE_SAMPLES as u64;
            let mut end = start + PAGE_SAMPLES as u64;
            let available = source.watermark();
            if source.is_complete() {
                end = end.min(available);
            }
            if end <= start || end > available {
                return Err(Unplaced::NoRoom);
            }
            let permit = arena.try_page().ok_or(Unplaced::NoRoom)?;
            let mut samples = vec![0_i16; usize::try_from(end - start).unwrap_or(0)];
            source
                .read_s16(start..end, &mut samples)
                .map_err(|e| Unplaced::Failed(format!("reading page {page}: {e}")))?;
            let bytes: Vec<u8> = samples.iter().flat_map(|s| s.to_le_bytes()).collect();
            let buffer = runtime
                .stream()
                .clone_htod(&bytes)
                .map_err(|e| Unplaced::Failed(format!("uploading page {page}: {e}")))?;
            // A page is read into a host vector and uploaded into its own allocation.
            observer.transfer(
                Direction::H2d,
                TransferKind::Pcm,
                bytes.len() as u64,
                Memory::Pageable,
            );
            uploaded += bytes.len() as u64;
            held[page] = Some(Page {
                buffer,
                _permit: permit,
            });
        }
        Ok(uploaded)
    }
}

impl PcmSource for JobPages {
    fn page_samples(&self) -> usize {
        PAGE_SAMPLES
    }

    fn with_device_pages(
        &self,
        pages: Range<usize>,
        read: &mut dyn FnMut(DevicePages<'_>) -> Result<(), DeviceError>,
    ) -> Result<(), DeviceError> {
        let held = self.pages.lock().unwrap_or_else(PoisonError::into_inner);
        let views = held
            .get(pages.clone())
            .and_then(|slice| {
                slice
                    .iter()
                    .map(|p| p.as_ref().map(|p| p.buffer.as_view()))
                    .collect::<Option<Vec<CudaView<'_, u8>>>>()
            })
            .ok_or_else(|| {
                DeviceError::Shape(format!("pages {pages:?} are not all on the device"))
            })?;
        read(DevicePages {
            first_page: pages.start,
            pages: &views,
            uploaded: None,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::{PAGE_SAMPLES, pages_of};

    const P: u64 = PAGE_SAMPLES as u64;

    /// A window of one span.
    fn span(r: std::ops::Range<u64>) -> Vec<std::ops::Range<u64>> {
        vec![r]
    }

    #[test]
    fn a_window_reads_the_pages_its_samples_fall_in() {
        assert_eq!(pages_of(&span(0..P)), 0..1);
        assert_eq!(pages_of(&span(P - 1..P + 1)), 0..2);
        // A window of VAD chunks spans every page from its first sample to its last.
        assert_eq!(pages_of(&[10..20, 3 * P + 5..3 * P + 9]), 0..4);
        assert_eq!(pages_of(&span(2 * P..2 * P + 1)), 2..3);
        assert_eq!(pages_of(&[]), 0..0);
        assert_eq!(pages_of(&span(5..5)), 0..0);
    }
}

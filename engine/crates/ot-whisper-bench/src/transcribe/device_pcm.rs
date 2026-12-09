//! `transcribe --device-pcm`: a recording's PCM uploaded once, as
//! s16 in 30 s pages, and every window cut from it on the device. It stands in for the engine's
//! DevicePcm arena (`ot-engine-gpu`'s `pcm.rs`), which this bench cannot depend on; the pages
//! and their numbering are the arena's, and the copy is metered as PCM.

use std::ops::Range;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaSlice, CudaView};
use ot_whisper::cuda::DeviceError;
use ot_whisper::input::{DevicePages, PcmSource, PcmWindow, WindowSource};
use ot_whisper::kernels::WhisperRuntime;
use ot_whisper::observe::{Direction, Memory, ModelObserver, TransferKind};

use super::dump::Window;

/// Samples per page: the arena's 30 s.
pub(crate) const PAGE_SAMPLES: usize = 480_000;

/// A recording's PCM on the device.
pub(crate) struct BenchPcm {
    pages: Vec<CudaSlice<u8>>,
}

impl std::fmt::Debug for BenchPcm {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("BenchPcm")
            .field("pages", &self.pages.len())
            .finish()
    }
}

impl BenchPcm {
    /// Uploads `pcm` once, page by page, on the runtime's stream (which the lane also runs on,
    /// so no event is needed), and reports the bytes to `observer`.
    ///
    /// # Errors
    ///
    /// The driver's error when an allocation or copy fails.
    pub(crate) fn upload(
        runtime: &WhisperRuntime,
        pcm: &[i16],
        observer: &dyn ModelObserver,
    ) -> Result<Self, DeviceError> {
        let stream = runtime.stream();
        let mut pages = Vec::with_capacity(pcm.len().div_ceil(PAGE_SAMPLES));
        for page in pcm.chunks(PAGE_SAMPLES) {
            let bytes: Vec<u8> = page.iter().flat_map(|s| s.to_le_bytes()).collect();
            pages.push(stream.clone_htod(&bytes)?);
            observer.transfer(
                Direction::H2d,
                TransferKind::Pcm,
                bytes.len() as u64,
                Memory::Pageable,
            );
        }
        Ok(Self { pages })
    }
}

impl PcmSource for BenchPcm {
    fn page_samples(&self) -> usize {
        PAGE_SAMPLES
    }

    fn with_device_pages(
        &self,
        pages: Range<usize>,
        read: &mut dyn FnMut(DevicePages<'_>) -> Result<(), DeviceError>,
    ) -> Result<(), DeviceError> {
        let held = self.pages.get(pages.clone()).ok_or_else(|| {
            DeviceError::Shape(format!("pages {pages:?} of {}", self.pages.len()))
        })?;
        let views: Vec<CudaView<'_, u8>> = held.iter().map(CudaSlice::as_view).collect();
        read(DevicePages {
            first_page: pages.start,
            pages: &views,
            uploaded: None,
        })
    }
}

/// The windows of a dump as device PCM windows of `source`.
#[must_use]
pub(crate) fn windows(source: &Arc<BenchPcm>, windows: &[Window]) -> Vec<WindowSource> {
    windows
        .iter()
        .map(|w| {
            let source: Arc<dyn PcmSource> = Arc::clone(source) as Arc<dyn PcmSource>;
            PcmWindow {
                source,
                ranges: w.ranges.iter().map(|[a, b]| *a..*b).collect(),
            }
            .into()
        })
        .collect()
}

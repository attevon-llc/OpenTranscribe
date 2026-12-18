//! The device front end of the CUDA lane: windows of device PCM to
//! the encoder's FP16 input, with nothing crossing PCIe but the window list and page table.
//!
//! Per batch: the stream waits on each source's upload event (`cuStreamWaitEvent`, never a host
//! sync), each window's ranges are gathered into its own 30 s slot by device-to-device copies,
//! and [`DeviceMel`] computes faster-whisper's features (`PadMode::FeaturesZero`) over the slots
//! straight into the encoder's input buffer.

use cudakit::cudarc::driver::{CudaSlice, CudaView, CudaViewMut};

use super::DeviceError;
use super::model::DeviceModel;
use crate::input::{DevicePages, PcmWindow};
use crate::kernels::mel::PcmPages;
use crate::mel::device::{DeviceMel, MelBatch, MelScratch, MelWindow};
use crate::mel::{PadMode, WINDOW_SAMPLES};
use crate::observe::{Direction, Memory, TransferKind};

/// Bytes of the control tables one batch of `windows` uploads: a page address and a start per
/// window, and four geometry words (`kernels::mel::MelKernels::frames`).
fn control_bytes(windows: usize) -> u64 {
    (windows * (8 + 8 + 4 * 4)) as u64
}

/// The gather slots, the log-mel and its scratch for batches of up to `max_batch` windows.
#[derive(Debug)]
pub struct DeviceInput {
    mel: DeviceMel,
    scratch: MelScratch,
    slots: CudaSlice<i16>,
    max_batch: usize,
}

impl DeviceInput {
    /// Loads the `wmel` area and allocates for `max_batch` windows.
    ///
    /// # Errors
    ///
    /// The area is not built for this device; an allocation fails.
    pub fn new(model: &DeviceModel<'_>, max_batch: usize) -> Result<Self, DeviceError> {
        let runtime = model.runtime();
        let max_batch = max_batch.max(1);
        let mel = model.device_mel().map_err(mel_error)?;
        let scratch = mel
            .scratch(runtime, max_batch, max_batch)
            .map_err(mel_error)?;
        Ok(Self {
            slots: runtime.stream().alloc_zeros(max_batch * WINDOW_SAMPLES)?,
            mel,
            scratch,
            max_batch,
        })
    }

    /// Device bytes [`Self::new`] allocates for `max_batch` windows of `n_mels` bins: the gather
    /// slots and the log-mel scratch (`MelScratch`).
    #[must_use]
    pub(crate) fn bytes(max_batch: usize, n_mels: usize) -> u64 {
        DeviceMel::scratch_bytes(max_batch, n_mels) + (max_batch * WINDOW_SAMPLES * 2) as u64
    }

    /// The features of `windows` into `out` (`[windows][n_mels][3000]` FP16 bits), queued on
    /// the model's stream.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] for more windows than the slots, an invalid window or a freed
    /// page; the driver's or cudakit's error.
    pub fn features(
        &mut self,
        model: &DeviceModel<'_>,
        windows: &[&PcmWindow],
        out: &mut CudaViewMut<'_, u16>,
    ) -> Result<(), DeviceError> {
        if windows.len() > self.max_batch {
            return Err(DeviceError::Shape(format!(
                "{} windows for a front end of {}",
                windows.len(),
                self.max_batch
            )));
        }
        let mut placed = Vec::with_capacity(windows.len());
        for (i, w) in windows.iter().enumerate() {
            w.check().map_err(mel_error)?;
            self.gather(model, w, i)?;
            placed.push(MelWindow {
                start: (i * WINDOW_SAMPLES) as u64,
                samples: w.samples(),
            });
        }
        let views: Vec<CudaView<'_, i16>> = (0..windows.len())
            .map(|i| {
                self.slots
                    .slice(i * WINDOW_SAMPLES..(i + 1) * WINDOW_SAMPLES)
            })
            .collect();
        let pages = PcmPages {
            pages: &views,
            page_samples: WINDOW_SAMPLES,
        };
        let batch = MelBatch {
            pcm: &pages,
            windows: &placed,
            mode: PadMode::FeaturesZero,
        };
        self.mel
            .run(model.runtime(), batch, &mut self.scratch, out)
            .map_err(mel_error)?;
        model.observer().transfer(
            Direction::H2d,
            TransferKind::Control,
            control_bytes(windows.len()),
            // The mel launcher's page tables, copied from host vectors (`kernels::mel`).
            Memory::Pageable,
        );
        Ok(())
    }

    /// Copies window `w`'s ranges, in order, to the front of slot `slot`.
    fn gather(
        &mut self,
        model: &DeviceModel<'_>,
        w: &PcmWindow,
        slot: usize,
    ) -> Result<(), DeviceError> {
        let stream = model.runtime().stream();
        let page_samples = w.source.page_samples().max(1) as u64;
        let mut at = slot * WINDOW_SAMPLES;
        for r in &w.ranges {
            let first = usize::try_from(r.start / page_samples).unwrap_or(usize::MAX);
            let last = usize::try_from((r.end - 1) / page_samples).unwrap_or(usize::MAX);
            let slots = &mut self.slots;
            w.source
                .with_device_pages(first..last + 1, &mut |pages: DevicePages<'_>| {
                    if let Some(event) = pages.uploaded {
                        stream.wait(event)?;
                    }
                    for (k, page) in pages.pages.iter().enumerate() {
                        let base = (pages.first_page + k) as u64 * page_samples;
                        let lo = r.start.max(base);
                        let hi = r.end.min(base + page_samples);
                        if lo >= hi {
                            continue;
                        }
                        let (from, n) = ((lo - base) as usize, (hi - lo) as usize);
                        let src = page.try_slice(from * 2..(from + n) * 2).ok_or_else(|| {
                            DeviceError::Shape(format!(
                                "page {} holds {} bytes, not samples {from}..{}",
                                pages.first_page + k,
                                page.len(),
                                from + n
                            ))
                        })?;
                        let src = samples_of(&src)?;
                        let mut dst = slots.slice_mut(at..at + n);
                        stream.memcpy_dtod(&src, &mut dst)?;
                        at += n;
                    }
                    Ok(())
                })?;
        }
        Ok(())
    }
}

/// `bytes` of little-endian s16 as samples.
fn samples_of<'a>(bytes: &CudaView<'a, u8>) -> Result<CudaView<'a, i16>, DeviceError> {
    // SAFETY: every bit pattern is a valid `i16`; the view starts on an even byte of a driver
    // allocation (allocations are 256-byte aligned and the gather slices pages at even byte
    // offsets), and `len / 2` samples cover at most the view's own bytes, which `transmute`
    // checks, so the new view stays inside the same allocation and borrow.
    unsafe { bytes.transmute::<i16>(bytes.len() / 2) }
        .ok_or_else(|| DeviceError::Shape("a PCM page view of an odd length".into()))
}

fn mel_error(e: crate::mel::MelError) -> DeviceError {
    DeviceError::Shape(format!("device log-mel: {e}"))
}

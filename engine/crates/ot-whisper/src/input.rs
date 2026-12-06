//! What a window is decoded from (D16, WN plan section 5.10): host features, or the window's
//! sample ranges of PCM that is already on the device.
//!
//! [`WindowSource::Pcm`] is the serving path. The audio crossed PCIe once, into the engine's
//! DevicePcm arena (`ot-engine-gpu`'s `pcm.rs`, L1-G2b); the CUDA lane orders its stream after the
//! arena's upload event (a stream wait, never a host sync), gathers each window's ranges into a
//! 30 s slot with device-to-device copies, runs the `wmel` kernels into the encoder's input and
//! encodes. No feature crosses PCIe. A window may be several ranges because faster-whisper's
//! batched pipeline concatenates VAD speech chunks into one window
//! (`transcribe.py:467-518` at 1.2.1).
//!
//! [`WindowSource::Features`] is the oracle path (`ot-whisper-bench transcribe` without
//! `--device-pcm`, every host-lane test): FP32 log-mel the device converts and uploads.
//!
//! This crate depends on no engine crate (WN-10), so the arena reaches it through
//! [`PcmSource`]: the engine wraps its `DevicePcm`, the bench its own pages.

use std::fmt;
use std::ops::Range;
use std::sync::Arc;

use cudakit::cudarc::driver::{CudaEvent, CudaView};

use crate::cuda::DeviceError;
use crate::lane::LaneError;
use crate::mel::{MelError, PadMode, WINDOW_SAMPLES};
use crate::reference::mel::log_mel;
use crate::reference::model::ModelError;

fn unreadable(e: &dyn fmt::Display) -> LaneError {
    LaneError::Model(ModelError::Shape(format!("PCM window: {e}")))
}

/// The device pages of a [`PcmSource`], as the gather reads them: sample `s` is element
/// `s % page_samples` of page `s / page_samples`, counted from `first_page`.
#[derive(Debug, Clone, Copy)]
pub struct DevicePages<'a> {
    /// Page number of `pages[0]`.
    pub first_page: usize,
    /// The pages, little-endian s16 bytes, each at least the samples it holds.
    pub pages: &'a [CudaView<'a, u8>],
    /// The upload event that covers every sample of these pages (`E_audio`), when the pages
    /// were uploaded on another stream; `None` when they are already complete.
    pub uploaded: Option<&'a CudaEvent>,
}

/// A job's PCM, as the Whisper front end reads it.
pub trait PcmSource: Send + Sync + fmt::Debug {
    /// Samples per page.
    fn page_samples(&self) -> usize;

    /// Samples of `range` on the host, for the host reference; `None` from a source that keeps
    /// no host copy.
    fn host_samples(&self, range: Range<u64>) -> Option<Vec<i16>> {
        let _ = range;
        None
    }

    /// Calls `read` with pages `pages` on the device, held for the call.
    ///
    /// # Errors
    ///
    /// [`DeviceError::Shape`] when a page is freed or the source has no device pages; whatever
    /// `read` returns.
    fn with_device_pages(
        &self,
        pages: Range<usize>,
        read: &mut dyn FnMut(DevicePages<'_>) -> Result<(), DeviceError>,
    ) -> Result<(), DeviceError> {
        let _ = (pages, read);
        Err(DeviceError::Shape(
            "this PCM source has no device pages".into(),
        ))
    }
}

/// A window cut from a [`PcmSource`]: the concatenation of `ranges`, at most 30 s.
#[derive(Debug, Clone)]
pub struct PcmWindow {
    /// The job's PCM.
    pub source: Arc<dyn PcmSource>,
    /// `[start, end)` sample ranges, in order.
    pub ranges: Vec<Range<u64>>,
}

impl PcmWindow {
    /// Samples of the window.
    #[must_use]
    pub fn samples(&self) -> usize {
        self.ranges
            .iter()
            .map(|r| usize::try_from(r.end.saturating_sub(r.start)).unwrap_or(usize::MAX))
            .fold(0, usize::saturating_add)
    }

    /// Checks the window fits a 30 s slot and its ranges are ordered and non-empty.
    ///
    /// # Errors
    ///
    /// [`MelError::WindowTooLong`] above 30 s; [`MelError::OutOfRange`] for an empty range or
    /// one that starts before the previous one ends.
    pub fn check(&self) -> Result<(), MelError> {
        let samples = self.samples();
        if samples > WINDOW_SAMPLES {
            return Err(MelError::WindowTooLong { samples });
        }
        let mut last = 0;
        for (index, r) in self.ranges.iter().enumerate() {
            if r.start < last || r.end <= r.start {
                return Err(MelError::OutOfRange {
                    index,
                    end: r.end,
                    available: last,
                });
            }
            last = r.end;
        }
        Ok(())
    }

    /// The window's FP32 log-mel `[n_mels][3000]` from the source's host samples, by the f64
    /// reference in faster-whisper's padding mode: what the host lane decodes.
    ///
    /// # Errors
    ///
    /// [`LaneError::Model`] when the source keeps no host copy or the window is invalid.
    pub fn host_features(&self, n_mels: usize) -> Result<Arc<[f32]>, LaneError> {
        self.check().map_err(|e| unreadable(&e))?;
        let mut pcm = Vec::with_capacity(self.samples());
        for r in &self.ranges {
            let part = self
                .source
                .host_samples(r.clone())
                .ok_or_else(|| unreadable(&"the PCM source keeps no host samples"))?;
            pcm.extend(part);
        }
        let mel = log_mel(&pcm, n_mels, PadMode::FeaturesZero).map_err(|e| unreadable(&e))?;
        Ok(mel.into_iter().map(|v| v as f32).collect())
    }
}

/// What a window is decoded from (module docs).
#[derive(Debug, Clone)]
pub enum WindowSource {
    /// FP32 log-mel `[n_mels][3000]`, mel-major, computed on the host and uploaded.
    Features(Arc<[f32]>),
    /// PCM already on the device; the features are computed there and never cross PCIe.
    Pcm(PcmWindow),
}

impl From<Arc<[f32]>> for WindowSource {
    fn from(features: Arc<[f32]>) -> Self {
        Self::Features(features)
    }
}

impl From<PcmWindow> for WindowSource {
    fn from(window: PcmWindow) -> Self {
        Self::Pcm(window)
    }
}

/// A run of consecutive windows of one encode batch that take the same input path.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum InputRun {
    /// Windows whose host features are converted and uploaded.
    Host(Range<usize>),
    /// Windows whose features the device computes from device PCM.
    Device(Range<usize>),
}

/// The input runs of a batch, in order: what the CUDA encoder stages, and so what crosses PCIe.
#[must_use]
pub fn runs(inputs: &[&WindowSource]) -> Vec<InputRun> {
    let mut out: Vec<InputRun> = Vec::new();
    for (i, input) in inputs.iter().enumerate() {
        let device = matches!(input, WindowSource::Pcm(_));
        match out.last_mut() {
            Some(InputRun::Device(r)) if device => r.end = i + 1,
            Some(InputRun::Host(r)) if !device => r.end = i + 1,
            _ => out.push(if device {
                InputRun::Device(i..i + 1)
            } else {
                InputRun::Host(i..i + 1)
            }),
        }
    }
    out
}
